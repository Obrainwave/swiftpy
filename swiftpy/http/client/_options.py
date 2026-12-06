"""
Validation and normalization of outbound HTTP client options.
"""

from __future__ import annotations

import math
import re
import ssl
from collections.abc import Mapping
from typing import Any, Final

import httpx

from swiftpy.http.client.uri_template import reject_control_chars

_HEADER_NAME_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$"
)

ALLOWED_HTTP_OPTIONS: Final[frozenset[str]] = frozenset(
    {
        "allow_redirects",
        "cert",
        "connect_timeout",
        "cookies",
        "debug",
        "follow_redirects",
        "http2",
        "limits",
        "max_redirects",
        "proxy",
        "timeout",
        "transport",
        "trust_env",
        "verify",
    }
)

EPHEMERAL_CLIENT_OPTION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "cert",
        "http2",
        "limits",
        "max_redirects",
        "proxy",
        "transport",
        "trust_env",
        "verify",
    }
)


def validate_non_negative_seconds(value: object, *, label: str) -> float:
    """Validate a finite non-negative timeout duration in seconds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be an int or float, got {type(value).__name__}")
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0.0:
        raise ValueError(f"{label} must be finite and >= 0, got {value!r}")
    return seconds


def validate_outbound_header_name(name: object) -> str:
    """Validate an outbound HTTP header name against RFC 9110 token syntax."""
    if not isinstance(name, str):
        raise TypeError(f"Header name must be a str, got {type(name).__name__}")
    if not name or not name.strip():
        raise ValueError("Header name must not be empty.")
    if "\r" in name or "\n" in name or "\x00" in name:
        raise ValueError("Header names and values must not contain CR or LF characters.")
    if not _HEADER_NAME_TOKEN_RE.match(name):
        raise ValueError(f"Invalid HTTP header name: {name!r}")
    return name


def validate_outbound_header_value(value: object) -> str:
    """Validate an outbound HTTP header value, rejecting CR/LF/NUL and control chars."""
    if not isinstance(value, str):
        raise TypeError(f"Header value must be a str, got {type(value).__name__}")
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError("Header names and values must not contain CR or LF characters.")
    for ch in value:
        code = ord(ch)
        if (code < 0x20 and ch != "\t") or code == 0x7F:
            raise ValueError("Header value must not contain control characters.")
    return value


def clone_cookie_option(cookies: Any) -> Any:
    """Return a defensive copy of a cookies option (``httpx.Cookies`` or ``dict``)."""
    if isinstance(cookies, httpx.Cookies):
        return httpx.Cookies(cookies)
    if isinstance(cookies, dict):
        return dict(cookies)
    return cookies


def _validate_cookies(cookies: object) -> httpx.Cookies | dict[str, str] | None:
    if cookies is None:
        return None
    if isinstance(cookies, httpx.Cookies):
        return httpx.Cookies(cookies)
    if isinstance(cookies, Mapping):
        validated: dict[str, str] = {}
        for k, v in cookies.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise TypeError("Option 'cookies' mapping keys and values must be strings.")
            if not k.strip():
                raise ValueError("Option 'cookies' keys must not be empty.")
            reject_control_chars(k, label="Cookie name")
            reject_control_chars(v, label="Cookie value")
            validated[k] = v
        return validated
    raise TypeError(
        f"Option 'cookies' must be a Mapping[str, str], httpx.Cookies, or None, got {type(cookies).__name__}"
    )


def _validate_cert(
    cert: object,
) -> str | tuple[str, str] | tuple[str, str, str] | None:
    if cert is None:
        return None
    if isinstance(cert, str):
        if not cert.strip():
            raise ValueError("Option 'cert' path must not be empty.")
        reject_control_chars(cert, label="Option 'cert'")
        return cert
    if isinstance(cert, tuple) and len(cert) in (2, 3):
        items: list[str] = []
        for item in cert:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("Option 'cert' tuple entries must be non-empty strings.")
            reject_control_chars(item, label="Option 'cert'")
            items.append(item)
        if len(items) == 2:
            return (items[0], items[1])
        return (items[0], items[1], items[2])
    raise TypeError(
        "Option 'cert' must be a cert path str, a 2/3-tuple of strings, or None."
    )


def normalize_and_validate_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """
    Validate outbound HTTP client options against an explicit allowlist and
    normalize ``allow_redirects`` into ``follow_redirects``.
    """
    if not isinstance(options, Mapping):
        raise TypeError(
            f"HTTP client options must be a Mapping, got {type(options).__name__}"
        )

    unknown_keys: list[str] = []
    for raw_key in options:
        if not isinstance(raw_key, str):
            raise TypeError(
                f"HTTP client option keys must be strings, got {type(raw_key).__name__}"
            )
        if raw_key not in ALLOWED_HTTP_OPTIONS:
            unknown_keys.append(raw_key)
    if unknown_keys:
        joined = ", ".join(sorted(unknown_keys))
        raise ValueError(f"Unsupported HTTP client option(s): {joined}")

    if "allow_redirects" in options and "follow_redirects" in options:
        allow_val = options["allow_redirects"]
        follow_val = options["follow_redirects"]
        if not isinstance(allow_val, bool) or not isinstance(follow_val, bool):
            raise TypeError(
                "Options 'allow_redirects' and 'follow_redirects' must be bool."
            )
        if allow_val is not follow_val:
            raise ValueError(
                "Conflicting 'allow_redirects' and 'follow_redirects' values provided."
            )

    normalized: dict[str, Any] = {}
    for key, val in options.items():
        if key in ("allow_redirects", "follow_redirects"):
            if not isinstance(val, bool):
                raise TypeError(f"Option '{key}' must be bool, got {type(val).__name__}")
            normalized["follow_redirects"] = val
        elif key in ("http2", "trust_env", "debug"):
            if not isinstance(val, bool):
                raise TypeError(f"Option '{key}' must be bool, got {type(val).__name__}")
            normalized[key] = val
        elif key == "max_redirects":
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(
                    f"Option 'max_redirects' must be a non-negative int, got {val!r}"
                )
            normalized[key] = val
        elif key == "verify":
            if not isinstance(val, (bool, str, ssl.SSLContext)):
                raise TypeError(
                    f"Option 'verify' must be bool, str, or ssl.SSLContext, got {type(val).__name__}"
                )
            if isinstance(val, str):
                if not val.strip():
                    raise ValueError("Option 'verify' CA bundle path must not be empty.")
                reject_control_chars(val, label="Option 'verify'")
            normalized[key] = val
        elif key == "cert":
            normalized[key] = _validate_cert(val)
        elif key == "proxy":
            if val is not None and not isinstance(val, (str, httpx.Proxy, httpx.URL)):
                raise TypeError(
                    f"Option 'proxy' must be str, httpx.Proxy, httpx.URL, or None, got {type(val).__name__}"
                )
            if isinstance(val, str):
                if not val.strip():
                    raise ValueError("Option 'proxy' must not be empty string.")
                reject_control_chars(val, label="Option 'proxy'")
            normalized[key] = val
        elif key == "limits":
            if not isinstance(val, httpx.Limits):
                raise TypeError(
                    f"Option 'limits' must be httpx.Limits, got {type(val).__name__}"
                )
            normalized[key] = val
        elif key == "timeout":
            if val is None or isinstance(val, httpx.Timeout):
                normalized[key] = val
            else:
                normalized[key] = validate_non_negative_seconds(
                    val, label="Option 'timeout'"
                )
        elif key == "connect_timeout":
            if val is None:
                normalized[key] = None
            else:
                normalized[key] = validate_non_negative_seconds(
                    val, label="Option 'connect_timeout'"
                )
        elif key == "cookies":
            normalized[key] = _validate_cookies(val)
        elif key == "transport":
            if val is not None and not isinstance(val, httpx.AsyncBaseTransport):
                raise TypeError(
                    "Option 'transport' must be an httpx.AsyncBaseTransport or None, "
                    f"got {type(val).__name__}"
                )
            normalized[key] = val

    return normalized


__all__ = [
    "ALLOWED_HTTP_OPTIONS",
    "EPHEMERAL_CLIENT_OPTION_KEYS",
    "clone_cookie_option",
    "normalize_and_validate_options",
    "validate_non_negative_seconds",
    "validate_outbound_header_name",
    "validate_outbound_header_value",
]
