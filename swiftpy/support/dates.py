"""
Timezone-aware datetime helpers for SwiftPY.
"""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo

from swiftpy.core.config import Config
from swiftpy.core.container import get_container
from swiftpy.scheduling.cron import resolve_timezone


def _resolve_configured_timezone() -> tzinfo:
    """Resolve ``app.timezone`` from active Config if set, else UTC (never OS local tz)."""
    cfg: Config | None = None
    try:
        c_inst = get_container()
        if c_inst.has(Config):
            cfg = c_inst.resolve(Config)
    except RuntimeError:
        cfg = None

    if cfg is not None and (cfg.has("app.timezone") or cfg.has("timezone")):
        raw_tz = cfg.get("app.timezone") if cfg.has("app.timezone") else cfg.get("timezone")
        if raw_tz is not None and raw_tz != "":
            tz_obj, _ = resolve_timezone(raw_tz)
            return tz_obj

    tz_obj, _ = resolve_timezone(None)
    return tz_obj


def now(tz: str | tzinfo | None = None) -> datetime:
    """Return a timezone-aware ``datetime`` for the current instant."""
    if tz is not None:
        tz_obj, _ = resolve_timezone(tz)
    else:
        tz_obj = _resolve_configured_timezone()
    return datetime.now(tz_obj)


def today(tz: str | tzinfo | None = None) -> datetime:
    """Return a timezone-aware ``datetime`` at the start of today (00:00:00, or first valid local instant on DST midnight gaps)."""
    current = now(tz)
    tz_obj = current.tzinfo
    midnight = current.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    if tz_obj is None:
        return midnight
    roundtrip = midnight.astimezone(UTC).astimezone(tz_obj)
    if roundtrip.replace(tzinfo=None) != midnight.replace(tzinfo=None):
        return roundtrip
    return midnight


__all__ = [
    "now",
    "today",
]
