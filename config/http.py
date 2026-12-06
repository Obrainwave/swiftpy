from __future__ import annotations

import json
from typing import Any

from swiftpy.helpers.helper import env, env_bool


def _parse_proxy_env(raw: Any) -> Any:
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, str):
        return raw
    stripped = raw.strip()
    if not stripped:
        empty: list[str] = []
        return empty
    if stripped.startswith("[") and stripped.endswith("]"):
        try:
            parsed = json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            return [stripped]
        if isinstance(parsed, list):
            return parsed
        return parsed
    return [entry.strip() for entry in stripped.split(",")]


_FALSY_ENV_STRINGS = frozenset({"0", "false", "no", "off"})
_TRUTHY_ENV_STRINGS = frozenset({"1", "true", "yes", "on"})


def _parse_int_env(name: str, default: int) -> int:
    raw = env(name, None)
    if raw is None:
        return default
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    text = str(raw).strip()
    if not text:
        return default
    return int(text)


def _parse_float_env(name: str, default: float) -> float:
    raw = env(name, None)
    if raw is None:
        return default
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return default
    return float(text)


def _parse_verify_env(name: str, default: bool = True) -> bool | str:
    raw = env(name, None)
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip()
    if not text:
        return default
    lowered = text.lower()
    if lowered in _TRUTHY_ENV_STRINGS:
        return True
    if lowered in _FALSY_ENV_STRINGS:
        return False
    # Preserve custom CA bundle filesystem paths instead of coercing to False.
    return text


def _parse_truncation_env(name: str, default: int | None = 120) -> int | None:
    raw = env(name, None)
    if raw is None:
        return default
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    text = str(raw).strip()
    if not text:
        return default
    if text.lower() in ("none", "false", "off", "disabled"):
        return None
    return int(text)


_RAW_TRUSTED_PROXIES = env("TRUSTED_PROXIES", env("HTTP_TRUSTED_PROXIES", "")) or ""
_RAW_MAX_CONTENT_LENGTH = env("HTTP_MAX_CONTENT_LENGTH", None)

CONFIG: dict[str, Any] = {
    "trusted_proxies": _parse_proxy_env(_RAW_TRUSTED_PROXIES),
    "max_body_size": int(
        env("HTTP_MAX_BODY_SIZE", str(2 * 1024 * 1024)) or (2 * 1024 * 1024)
    ),
    "max_content_length": (
        int(_RAW_MAX_CONTENT_LENGTH)
        if _RAW_MAX_CONTENT_LENGTH not in (None, "")
        else None
    ),
    "max_json_depth": int(env("HTTP_MAX_JSON_DEPTH", "32") or "32"),
    "client": {
        "timeout": _parse_float_env("HTTP_CLIENT_TIMEOUT", 30.0),
        "connect_timeout": _parse_float_env("HTTP_CLIENT_CONNECT_TIMEOUT", 10.0),
        "max_connections": _parse_int_env("HTTP_CLIENT_MAX_CONNECTIONS", 100),
        "max_keepalive_connections": _parse_int_env(
            "HTTP_CLIENT_MAX_KEEPALIVE_CONNECTIONS", 20
        ),
        "keepalive_expiry": _parse_float_env("HTTP_CLIENT_KEEPALIVE_EXPIRY", 30.0),
        "follow_redirects": env_bool("HTTP_CLIENT_FOLLOW_REDIRECTS", True),
        "max_redirects": _parse_int_env("HTTP_CLIENT_MAX_REDIRECTS", 20),
        "verify": _parse_verify_env("HTTP_CLIENT_VERIFY", True),
        "truncate_exceptions_at": _parse_truncation_env(
            "HTTP_CLIENT_TRUNCATE_EXCEPTIONS_AT", 120
        ),
    },
}
