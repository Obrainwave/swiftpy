"""
Debug output (``dump``, ``dd``) helpers for SwiftPY.
"""

from __future__ import annotations

import io
import pprint
import sys
from typing import Any, Final, NoReturn

from swiftpy.core.config import Config
from swiftpy.core.container import get_container
from swiftpy.http.exceptions import HttpException

_MAX_DUMP_CHARS: Final[int] = 65_536
_MAX_SCAN_ITEMS: Final[int] = 4_096
_MAX_SANITIZE_DEPTH: Final[int] = 8
_TRUNCATION_SUFFIX: Final[str] = "\n... [truncated]"
_SILENCED_ENVS: Final[frozenset[str]] = frozenset({"production", "prod", "staging"})
_FALSY_DEBUG_STRINGS: Final[frozenset[str]] = frozenset({"", "0", "false", "no", "off"})


class _DumpLimitReached(Exception):
    """Internal control-flow signal to abort PrettyPrinter once the char cap is exceeded."""


class _RedactedRepr:
    """Lightweight placeholder whose ``repr()`` renders a fixed redacted marker."""

    __slots__ = ("_text",)

    def __init__(self, text: str) -> None:
        self._text = text

    def __repr__(self) -> str:
        return self._text


class _BoundedBuffer(io.StringIO):
    """Character-bounded ``StringIO`` stream for ``pprint.PrettyPrinter``."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self._written = 0
        self._limit = limit
        self.truncated = False

    def write(self, data: str) -> int:
        if not data:
            return 0
        remaining = self._limit - self._written
        if len(data) > remaining:
            if remaining > 0:
                super().write(data[:remaining])
                self._written += remaining
            self.truncated = True
            raise _DumpLimitReached
        written = super().write(data)
        self._written += written
        return written


class DumpAndDie(HttpException):
    """
    Raised by ``dd()`` to halt request or script execution without exposing
    dumped values in HTTP responses or terminating ASGI worker processes.
    """

    status_code = 500
    message = "Execution halted by dd()."
    _is_dump_and_die: Final[bool] = True


def _active_config() -> Config | None:
    try:
        c_inst = get_container()
        if c_inst.has(Config):
            resolved: Config = c_inst.resolve(Config)
            return resolved
    except RuntimeError:
        return None
    return None


def _parse_debug_flag(raw_debug: object) -> bool:
    if raw_debug is None:
        return False
    if isinstance(raw_debug, bool):
        return raw_debug
    if isinstance(raw_debug, str):
        return raw_debug.strip().lower() not in _FALSY_DEBUG_STRINGS
    return bool(raw_debug)


def _is_production_silenced() -> bool:
    """Return True when config declares production/staging with debug disabled."""
    cfg = _active_config()
    if cfg is None:
        return False
    raw_env = cfg.get("app.env") if cfg.has("app.env") else cfg.get("env")
    if not isinstance(raw_env, str):
        return False
    if raw_env.strip().lower() not in _SILENCED_ENVS:
        return False
    raw_debug = cfg.get("app.debug") if cfg.has("app.debug") else cfg.get("debug")
    return not _parse_debug_flag(raw_debug)


def _sanitize_for_dump(
    value: Any,
    *,
    depth: int = 0,
    visiting: set[int] | None = None,
) -> Any:
    """Redact Config/ORM ``__hidden__`` fields and pre-clamp huge strings without breaking cycles."""
    if isinstance(value, Config):
        return _RedactedRepr("<Config [redacted]>")

    if isinstance(value, str):
        if len(value) > _MAX_DUMP_CHARS + 1:
            return value[: _MAX_DUMP_CHARS + 1]
        return value

    if isinstance(value, (bytes, bytearray)):
        if len(value) > _MAX_DUMP_CHARS + 1:
            return bytes(value[: _MAX_DUMP_CHARS + 1])
        return value

    if getattr(type(value), "_is_swiftpy_model", False) is True:
        base_hidden = set(getattr(value, "__hidden__", ()) or ())
        temp_hidden = set(getattr(value, "_temp_hidden", ()) or ())
        temp_visible = set(getattr(value, "_temp_visible", ()) or ())
        hidden = (base_hidden | temp_hidden) - temp_visible
        get_attrs = getattr(value, "get_attributes", None)
        raw_attrs = get_attrs() if callable(get_attrs) else None
        if isinstance(raw_attrs, dict):
            redacted: dict[str, Any] = {}
            for idx, (k, v) in enumerate(raw_attrs.items()):
                if idx >= _MAX_SCAN_ITEMS:
                    break
                if k in hidden:
                    redacted[str(k)] = "[REDACTED]"
                elif depth < _MAX_SANITIZE_DEPTH:
                    redacted[str(k)] = _sanitize_for_dump(
                        v, depth=depth + 1, visiting=visiting
                    )
                else:
                    redacted[str(k)] = v
            return {type(value).__name__: redacted}
        return _RedactedRepr(f"<{type(value).__name__} [redacted]>")

    if depth >= _MAX_SANITIZE_DEPTH:
        return value

    if isinstance(value, (list, tuple, dict, set, frozenset)):
        obj_id = id(value)
        active_visiting = visiting if visiting is not None else set()
        if obj_id in active_visiting:
            return value
        active_visiting.add(obj_id)
        try:
            if isinstance(value, dict):
                changed = False
                out_dict: dict[Any, Any] = {}
                for idx, (k, v) in enumerate(value.items()):
                    if idx >= _MAX_SCAN_ITEMS:
                        remaining = len(value) - _MAX_SCAN_ITEMS
                        out_dict[_RedactedRepr("...")] = _RedactedRepr(
                            f"... [truncated] (+{remaining} more entries)"
                        )
                        changed = True
                        break
                    sk = _sanitize_for_dump(k, depth=depth + 1, visiting=active_visiting)
                    sv = _sanitize_for_dump(v, depth=depth + 1, visiting=active_visiting)
                    if sk is not k or sv is not v:
                        changed = True
                    out_dict[sk] = sv
                return out_dict if changed else value

            if isinstance(value, list):
                changed = False
                out_list: list[Any] = []
                for idx, item in enumerate(value):
                    if idx >= _MAX_SCAN_ITEMS:
                        remaining = len(value) - _MAX_SCAN_ITEMS
                        out_list.append(
                            _RedactedRepr(f"... [truncated] (+{remaining} more items)")
                        )
                        changed = True
                        break
                    si = _sanitize_for_dump(item, depth=depth + 1, visiting=active_visiting)
                    if si is not item:
                        changed = True
                    out_list.append(si)
                return out_list if changed else value

            if isinstance(value, tuple):
                changed = False
                out_items: list[Any] = []
                for idx, item in enumerate(value):
                    if idx >= _MAX_SCAN_ITEMS:
                        remaining = len(value) - _MAX_SCAN_ITEMS
                        out_items.append(
                            _RedactedRepr(f"... [truncated] (+{remaining} more items)")
                        )
                        changed = True
                        break
                    si = _sanitize_for_dump(item, depth=depth + 1, visiting=active_visiting)
                    if si is not item:
                        changed = True
                    out_items.append(si)
                return tuple(out_items) if changed else value

            # set / frozenset
            changed = False
            out_set: list[Any] = []
            for idx, item in enumerate(value):
                if idx >= _MAX_SCAN_ITEMS:
                    remaining = len(value) - _MAX_SCAN_ITEMS
                    out_set.append(
                        _RedactedRepr(f"... [truncated] (+{remaining} more items)")
                    )
                    changed = True
                    break
                si = _sanitize_for_dump(item, depth=depth + 1, visiting=active_visiting)
                if si is not item:
                    changed = True
                out_set.append(si)
            if not changed:
                return value
            return frozenset(out_set) if isinstance(value, frozenset) else set(out_set)
        finally:
            active_visiting.discard(obj_id)

    return value


def _format_bounded(value: object) -> str:
    sanitized = _sanitize_for_dump(value)
    buf = _BoundedBuffer(_MAX_DUMP_CHARS + 1)
    printer = pprint.PrettyPrinter(depth=_MAX_SANITIZE_DEPTH, sort_dicts=False, stream=buf)
    try:
        printer.pprint(sanitized)
    except _DumpLimitReached:
        return buf.getvalue()[:_MAX_DUMP_CHARS] + _TRUNCATION_SUFFIX

    text = buf.getvalue().removesuffix("\n")
    if len(text) > _MAX_DUMP_CHARS:
        return text[:_MAX_DUMP_CHARS] + _TRUNCATION_SUFFIX
    return text


def dump(*values: object) -> None:
    """
    Pretty-print ``values`` to ``sys.stderr`` with bounded depth, memory, and size,
    redacting ``Config`` instances and ORM ``__hidden__`` fields.
    Silenced when ``app.env`` is production/staging and ``app.debug`` is false.
    """
    if not values or _is_production_silenced():
        return

    for value in values:
        formatted = _format_bounded(value)
        sys.stderr.write(f"{formatted}\n")
    sys.stderr.flush()


def dd(*values: object) -> NoReturn:
    """Dump ``values`` to ``sys.stderr`` and halt execution via ``DumpAndDie``."""
    dump(*values)
    raise DumpAndDie()


__all__ = [
    "DumpAndDie",
    "dd",
    "dump",
]
