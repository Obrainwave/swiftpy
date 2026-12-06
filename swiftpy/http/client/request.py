"""
Outbound HTTP request wrapper with immutable header manipulation and credential redaction.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Final, Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from swiftpy.http.client._options import (
    validate_outbound_header_name,
    validate_outbound_header_value,
)
from swiftpy.http.response import ResponseHeaders

_MAX_DEBUG_BODY_CHARS: Final[int] = 4_096
_SENSITIVE_HEADER_NAMES: Final[frozenset[str]] = frozenset(
    {
        "api-key",
        "authorization",
        "cookie",
        "proxy-authenticate",
        "proxy-authorization",
        "set-cookie",
        "www-authenticate",
        "x-access-token",
        "x-api-key",
        "x-auth-token",
    }
)
_SENSITIVE_FIELD_NAMES: Final[frozenset[str]] = frozenset(
    {
        "access-token",
        "access_token",
        "api-key",
        "api_key",
        "api_secret",
        "apikey",
        "auth",
        "auth_token",
        "authorization",
        "bearer",
        "client-secret",
        "client_secret",
        "cookie",
        "id_token",
        "jwt",
        "key",
        "passphrase",
        "passwd",
        "password",
        "private-key",
        "private_key",
        "refresh-token",
        "refresh_token",
        "secret",
        "secret_key",
        "session",
        "session_id",
        "sig",
        "signature",
        "token",
        "x-api-key",
        "x_api_key",
    }
)
_URL_USERINFO_IN_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"(https?://)([^/\s@]+)@"
)
_QUERY_SECRET_IN_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"([?&](?:access[_-]?token|api[_-]?key|apikey|api[_-]?secret|auth|auth[_-]?token|client[_-]?secret|id[_-]?token|jwt|key|passwd|password|refresh[_-]?token|secret|secret[_-]?key|session|session[_-]?id|sig|signature|token)=)([^&\s\"'<>#]+)",
    re.IGNORECASE,
)
_AUTH_HEADER_IN_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"(Authorization\s*:\s*(?:Bearer|Basic|Token|Digest)\s+)[^\s\"',}]+",
    re.IGNORECASE,
)
_BEARER_IN_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]{4,}",
    re.IGNORECASE,
)
_BASIC_B64_IN_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(Basic)\s+(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)",
)
_JSON_SECRET_IN_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r'("(?:access[_-]?token|api[_-]?key|apikey|api[_-]?secret|auth[_-]?token|authorization|client[_-]?secret|id[_-]?token|jwt|passphrase|passwd|password|private[_-]?key|refresh[_-]?token|secret|secret[_-]?key|session[_-]?id|token|x[_-]api[_-]key)"\s*:\s*)"([^"]*)"',
    re.IGNORECASE,
)


def redact_url_userinfo(url: str) -> str:
    """Mask embedded ``user:pass@`` credentials in URLs for logs and debug snapshots."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    _, host_port = parts.netloc.rsplit("@", 1)
    masked_netloc = f"[REDACTED]@{host_port}"
    return urlunsplit(
        (parts.scheme, masked_netloc, parts.path, parts.query, parts.fragment)
    )


def redact_url(url: str) -> str:
    """Mask embedded ``user:pass@`` credentials and sensitive query parameters in ``url``."""
    parts = urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc:
        _, host_port = netloc.rsplit("@", 1)
        netloc = f"[REDACTED]@{host_port}"

    query = parts.query
    if query:
        redacted_pairs: list[tuple[str, str]] = []
        changed = False
        for k, v in parse_qsl(query, keep_blank_values=True):
            if k.lower() in _SENSITIVE_FIELD_NAMES and v != "":
                redacted_pairs.append((k, "[REDACTED]"))
                changed = True
            else:
                redacted_pairs.append((k, v))
        if changed:
            query = urlencode(redacted_pairs, safe="[]")

    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def redact_sensitive_text(text: str) -> str:
    """Scrub URL userinfo, sensitive query params, auth headers, and JSON secret fields."""
    if not text:
        return text
    scrubbed = _URL_USERINFO_IN_TEXT_RE.sub(r"\1[REDACTED]@", text)
    scrubbed = _QUERY_SECRET_IN_TEXT_RE.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _AUTH_HEADER_IN_TEXT_RE.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _BEARER_IN_TEXT_RE.sub(r"\1 [REDACTED]", scrubbed)
    scrubbed = _BASIC_B64_IN_TEXT_RE.sub(r"\1 [REDACTED]", scrubbed)
    scrubbed = _JSON_SECRET_IN_TEXT_RE.sub(r'\1"[REDACTED]"', scrubbed)
    return scrubbed


def redact_headers(headers: ResponseHeaders) -> dict[str, str | list[str]]:
    """Return a JSON-friendly dictionary of headers with sensitive credentials masked."""
    result: dict[str, str | list[str]] = {}
    for name in headers:
        if name.lower() in _SENSITIVE_HEADER_NAMES:
            result[name] = "[REDACTED]"
            continue
        values = headers.getlist(name)
        result[name] = values[0] if len(values) == 1 else values
    return result


def _redact_mapping_values(data: Any, *, depth: int = 0) -> Any:
    if depth >= 6:
        return "[TRUNCATED]"
    if isinstance(data, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if key_str.lower() in _SENSITIVE_FIELD_NAMES:
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = _redact_mapping_values(v, depth=depth + 1)
        return cleaned
    if isinstance(data, list):
        return [_redact_mapping_values(item, depth=depth + 1) for item in data[:100]]
    return data


class HttpRequest:
    """
    Wrapper around an outgoing ``httpx.Request`` providing SwiftPY header
    immutability helpers, payload inspection, and credential-safe debug snapshots.
    """

    def __init__(
        self,
        httpx_request: httpx.Request,
        *,
        is_json: bool = False,
        is_form: bool = False,
        is_multipart: bool = False,
        payload_data: Mapping[str, Any] | None = None,
        content_cache: bytes | None = None,
    ) -> None:
        self._httpx_request: httpx.Request = httpx_request
        self._is_json: bool = is_json
        self._is_form: bool = is_form
        self._is_multipart: bool = is_multipart
        self._payload_data: dict[str, Any] | None = (
            dict(payload_data) if payload_data is not None else None
        )
        self._content_cache: bytes | None = content_cache

    def method(self) -> str:
        """Return the uppercase HTTP method (e.g., ``'GET'``, ``'POST'``)."""
        return self._httpx_request.method

    def url(self) -> str:
        """Return the full request URL as a string."""
        return str(self._httpx_request.url)

    def headers(self) -> ResponseHeaders:
        """Return a defensive copy of the request's ``ResponseHeaders``."""
        return ResponseHeaders(list(self._httpx_request.headers.multi_items()))

    def header(self, name: str) -> str:
        """Return the case-insensitive value of ``name``, or ``''`` if absent."""
        if not isinstance(name, str):
            raise TypeError(f"Header name must be a str, got {type(name).__name__}")
        return str(self._httpx_request.headers.get(name, ""))

    def has_header(self, name: str) -> bool:
        """Return True when ``name`` is present on the request (case-insensitive)."""
        if not isinstance(name, str):
            return False
        return name in self._httpx_request.headers

    async def ensure_read(self) -> bytes:
        """Asynchronously buffer streaming request content (e.g., multipart payloads)."""
        if self._content_cache is None:
            self._content_cache = await self._httpx_request.aread()
        return self._content_cache

    def content(self) -> bytes:
        """Return the raw request body bytes."""
        if self._content_cache is not None:
            return self._content_cache
        return self._httpx_request.content

    def body(self) -> str:
        """Return the request body decoded as UTF-8."""
        return self.content().decode("utf-8", errors="replace")

    def data(self) -> dict[str, Any]:
        """Return structured payload fields when present (JSON mapping, form, or query)."""
        if self._payload_data is not None:
            return dict(self._payload_data)
        raw = self.content()
        if raw and self.is_json():
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return {}
            if isinstance(parsed, dict):
                return parsed
        if raw and self.is_form():
            try:
                decoded = raw.decode("utf-8")
            except UnicodeDecodeError:
                return {}
            return dict(parse_qsl(decoded, keep_blank_values=True))
        return {}

    def is_json(self) -> bool:
        """Return True when the request sends a JSON content type."""
        if self._is_json:
            return True
        media = self.header("content-type").split(";", 1)[0].strip().lower()
        return media == "application/json" or media.endswith("+json")

    def is_form(self) -> bool:
        """Return True when the request sends ``application/x-www-form-urlencoded``."""
        if self._is_form:
            return True
        media = self.header("content-type").split(";", 1)[0].strip().lower()
        return media == "application/x-www-form-urlencoded"

    def is_multipart(self) -> bool:
        """Return True when the request sends ``multipart/form-data``."""
        if self._is_multipart:
            return True
        media = self.header("content-type").split(";", 1)[0].strip().lower()
        return media == "multipart/form-data"

    def _clone_with_headers(self, updated_headers: ResponseHeaders) -> Self:
        raw_items = updated_headers.raw_items()
        cached = self._content_cache
        if cached is None:
            try:
                cached = self._httpx_request.content
            except httpx.RequestNotRead:
                cached = None

        if cached is not None:
            cloned_httpx = httpx.Request(
                self._httpx_request.method,
                self._httpx_request.url,
                headers=raw_items,
                content=cached,
                extensions=dict(self._httpx_request.extensions),
            )
        else:
            cloned_httpx = httpx.Request(
                self._httpx_request.method,
                self._httpx_request.url,
                headers=raw_items,
                stream=self._httpx_request.stream,
                extensions=dict(self._httpx_request.extensions),
            )

        old_ct = self.header("content-type").split(";", 1)[0].strip().lower()
        new_ct = updated_headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if old_ct != new_ct:
            is_json = new_ct == "application/json" or new_ct.endswith("+json")
            is_form = new_ct == "application/x-www-form-urlencoded"
            is_multipart = new_ct == "multipart/form-data"
        else:
            is_json = self._is_json
            is_form = self._is_form
            is_multipart = self._is_multipart

        return self.__class__(
            cloned_httpx,
            is_json=is_json,
            is_form=is_form,
            is_multipart=is_multipart,
            payload_data=self._payload_data,
            content_cache=cached,
        )

    def with_header(self, name: str, value: str) -> Self:
        """Return a new ``HttpRequest`` with header ``name`` set to ``value``."""
        safe_name = validate_outbound_header_name(name)
        safe_value = validate_outbound_header_value(value)
        hdrs = self.headers()
        hdrs[safe_name] = safe_value
        return self._clone_with_headers(hdrs)

    def with_headers(self, headers: Mapping[str, str]) -> Self:
        """Return a new ``HttpRequest`` with ``headers`` merged case-insensitively."""
        if not isinstance(headers, Mapping):
            raise TypeError(
                f"with_headers() expects a Mapping[str, str], got {type(headers).__name__}"
            )
        hdrs = self.headers()
        for k, v in headers.items():
            hdrs[validate_outbound_header_name(k)] = validate_outbound_header_value(v)
        return self._clone_with_headers(hdrs)

    def with_body(
        self,
        content: bytes | bytearray | str,
        content_type: str | None = None,
    ) -> Self:
        """Return a new ``HttpRequest`` with a replaced body and optional ``Content-Type``."""
        if isinstance(content, str):
            raw_bytes = content.encode("utf-8")
        elif isinstance(content, bytes):
            raw_bytes = content
        elif isinstance(content, bytearray):
            raw_bytes = bytes(content)
        else:
            raise TypeError(
                f"HttpRequest.with_body() expects bytes, bytearray, or str, got {type(content).__name__}"
            )
        hdrs = self.headers()
        if content_type is not None:
            hdrs["Content-Type"] = validate_outbound_header_value(content_type)
        if "transfer-encoding" in hdrs:
            del hdrs["transfer-encoding"]
        hdrs["Content-Length"] = str(len(raw_bytes))
        cloned_httpx = httpx.Request(
            self._httpx_request.method,
            self._httpx_request.url,
            headers=hdrs.raw_items(),
            content=raw_bytes,
            extensions=dict(self._httpx_request.extensions),
        )
        media = hdrs.get("content-type", "").split(";", 1)[0].strip().lower()
        return self.__class__(
            cloned_httpx,
            is_json=media == "application/json" or media.endswith("+json"),
            is_form=media == "application/x-www-form-urlencoded",
            is_multipart=media == "multipart/form-data",
            payload_data=None,
            content_cache=raw_bytes,
        )

    def without_header(self, name: str) -> Self:
        """Return a new ``HttpRequest`` with header ``name`` removed."""
        if not isinstance(name, str):
            raise TypeError(f"Header name must be a str, got {type(name).__name__}")
        hdrs = self.headers()
        if name in hdrs:
            del hdrs[name]
        return self._clone_with_headers(hdrs)

    def to_debug_dict(
        self,
        *,
        auth_type: str | None = None,
        timeout: float | httpx.Timeout | None = None,
        connect_timeout: float | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build a credential-redacted snapshot dictionary for ``dump()`` / ``dd()``."""
        snapshot: dict[str, Any] = {
            "method": self.method(),
            "url": redact_url(self.url()),
            "headers": redact_headers(self.headers()),
        }
        if auth_type is not None:
            snapshot["auth"] = f"<{auth_type} [REDACTED]>"
        if timeout is not None:
            snapshot["timeout"] = str(timeout) if isinstance(timeout, httpx.Timeout) else timeout
        if connect_timeout is not None:
            snapshot["connect_timeout"] = connect_timeout
        if options:
            safe_opts = {
                k: ("[REDACTED]" if k in ("cookies", "proxy", "cert") else v)
                for k, v in options.items()
                if k != "transport"
            }
            if safe_opts:
                snapshot["options"] = safe_opts

        try:
            raw_bytes = self.content()
        except httpx.RequestNotRead:
            snapshot["body"] = "<unread streaming body>"
            return snapshot

        if raw_bytes:
            if self.is_json():
                try:
                    parsed = json.loads(raw_bytes.decode("utf-8"))
                    snapshot["body"] = _redact_mapping_values(parsed)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    snapshot["body"] = redact_sensitive_text(
                        raw_bytes[:_MAX_DEBUG_BODY_CHARS].decode(
                            "utf-8", errors="replace"
                        )
                    )
            elif self.is_form():
                try:
                    pairs = dict(parse_qsl(raw_bytes.decode("utf-8"), keep_blank_values=True))
                    snapshot["body"] = _redact_mapping_values(pairs)
                except UnicodeDecodeError:
                    snapshot["body"] = f"<{len(raw_bytes)} bytes>"
            elif self.is_multipart():
                snapshot["body"] = f"<multipart/form-data {len(raw_bytes)} bytes>"
            else:
                text = redact_sensitive_text(raw_bytes.decode("utf-8", errors="replace"))
                if len(text) > _MAX_DEBUG_BODY_CHARS:
                    text = f"{text[:_MAX_DEBUG_BODY_CHARS]}... [truncated]"
                snapshot["body"] = text

        return snapshot

    def to_httpx(self) -> httpx.Request:
        """Return the underlying ``httpx.Request``."""
        return self._httpx_request

    def __repr__(self) -> str:
        return f"HttpRequest(method={self.method()!r}, url={redact_url(self.url())!r})"


__all__ = [
    "HttpRequest",
    "redact_headers",
    "redact_sensitive_text",
    "redact_url",
    "redact_url_userinfo",
]
