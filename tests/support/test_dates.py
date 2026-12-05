from __future__ import annotations

import os
import time
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

import pytest

from swiftpy import Application, helpers, now, support, today
from swiftpy.core import container as container_module
from swiftpy.helpers import helper as helper_module
from swiftpy.scheduling.exceptions import InvalidTimezoneError
from swiftpy.support import dates as dates_module


def test_dates_helper_exports_identity() -> None:
    assert now is dates_module.now
    assert today is dates_module.today
    assert support.now is dates_module.now
    assert support.today is dates_module.today
    assert helpers.now is dates_module.now
    assert helpers.today is dates_module.today
    assert helper_module.now is dates_module.now
    assert helper_module.today is dates_module.today


def test_now_and_today_timezone_resolution_and_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Preserve original host TZ across tzset()
    had_tz = "TZ" in os.environ
    orig_tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        # Freeze clock near UTC midnight boundary (2026-12-04 23:30:00 UTC)
        frozen_utc = datetime(2026, 12, 4, 23, 30, 0, tzinfo=UTC)

        class _FrozenClock:
            @staticmethod
            def now(tz: tzinfo | None = None) -> datetime:
                return frozen_utc.astimezone(tz) if tz is not None else frozen_utc

        monkeypatch.setattr(dates_module, "datetime", _FrozenClock)

        Application(auto_discover_providers=False, config={"app": {}})
        current_utc = now()
        today_utc = today()
        assert current_utc == frozen_utc
        assert current_utc.tzinfo is UTC
        assert today_utc.tzinfo is UTC
        assert (
            today_utc.hour,
            today_utc.minute,
            today_utc.second,
            today_utc.microsecond,
            today_utc.fold,
        ) == (0, 0, 0, 0, 0)
        assert today_utc.date() == date(2026, 12, 4)

        # Opposite sides of date boundary from UTC (23:30 UTC -> 08:30 next day in Tokyo, 15:30 same day in LA)
        assert today("Asia/Tokyo").date() == date(2026, 12, 5)
        assert today("America/Los_Angeles").date() == date(2026, 12, 4)

        # 2. Explicit timezone overrides config
        Application(
            auto_discover_providers=False,
            config={"app": {"timezone": "Asia/Tokyo"}},
        )
        tokyo_now = now()
        assert isinstance(tokyo_now.tzinfo, ZoneInfo)
        assert tokyo_now.tzinfo.key == "Asia/Tokyo"
        assert tokyo_now.utcoffset() == timedelta(hours=9)

        ny_now = now("America/New_York")
        assert isinstance(ny_now.tzinfo, ZoneInfo)
        assert ny_now.tzinfo.key == "America/New_York"

        fixed_tz = timezone(timedelta(hours=2))
        fixed_now = now(fixed_tz)
        assert fixed_now.tzinfo is fixed_tz

        ny_today = today("America/New_York")
        assert isinstance(ny_today.tzinfo, ZoneInfo)
        assert ny_today.tzinfo.key == "America/New_York"
        assert (ny_today.hour, ny_today.minute, ny_today.second, ny_today.microsecond) == (
            0,
            0,
            0,
            0,
        )
        assert ny_today.utcoffset() is not None

        # 3. APP_TIMEZONE loaded from config/app.py, and explicit arg overrides APP_TIMEZONE
        monkeypatch.setenv("APP_TIMEZONE", "Europe/London")
        Application(auto_discover_providers=False)
        london_now = now()
        assert isinstance(london_now.tzinfo, ZoneInfo)
        assert london_now.tzinfo.key == "Europe/London"

        override_now = now("Asia/Tokyo")
        override_today = today("Asia/Tokyo")
        assert isinstance(override_now.tzinfo, ZoneInfo)
        assert override_now.tzinfo.key == "Asia/Tokyo"
        assert isinstance(override_today.tzinfo, ZoneInfo)
        assert override_today.tzinfo.key == "Asia/Tokyo"
        assert override_today.date() == date(2026, 12, 5)

        # 4. Unbootstrapped container falls back strictly to UTC (never OS local TZ)
        monkeypatch.setattr(container_module, "_container_fallback", None)
        token = container_module._container_var.set(None)
        try:
            fallback_now = now()
            assert fallback_now.tzinfo is UTC
        finally:
            container_module._container_var.reset(token)
    finally:
        if had_tz and orig_tz is not None:
            os.environ["TZ"] = orig_tz
        else:
            os.environ.pop("TZ", None)
        if hasattr(time, "tzset"):
            time.tzset()


def test_now_and_today_reject_invalid_timezones() -> None:
    Application(auto_discover_providers=False, config={"app": {}})
    for bad_tz in ("Mars/Invalid", "", "   "):
        with pytest.raises(InvalidTimezoneError):
            now(bad_tz)
        with pytest.raises(InvalidTimezoneError):
            today(bad_tz)

    Application(
        auto_discover_providers=False,
        config={"app": {"timezone": "Invalid/ConfigZone"}},
    )
    with pytest.raises(InvalidTimezoneError):
        now()
    with pytest.raises(InvalidTimezoneError):
        today()


def test_today_midnight_across_dst_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Application(auto_discover_providers=False, config={"app": {}})

    # Simulate fall-back DST moment in America/New_York (2026-11-01 01:30 EDT/EST, fold=1)
    dst_dt = datetime(2026, 11, 1, 1, 30, 0, tzinfo=ZoneInfo("America/New_York"), fold=1)
    monkeypatch.setattr(dates_module, "now", lambda tz=None: dst_dt)

    midnight = today("America/New_York")
    assert midnight.year == 2026
    assert midnight.month == 11
    assert midnight.day == 1
    assert (midnight.hour, midnight.minute, midnight.second, midnight.microsecond, midnight.fold) == (
        0,
        0,
        0,
        0,
        0,
    )
    assert midnight.utcoffset() == timedelta(hours=-4)

    # Simulate spring-forward midnight DST gap in America/Havana (2026-03-08 00:00 -> 01:00)
    havana = ZoneInfo("America/Havana")
    havana_noon = datetime(2026, 3, 8, 12, 0, 0, tzinfo=havana)
    monkeypatch.setattr(dates_module, "now", lambda tz=None: havana_noon)
    havana_start = today("America/Havana")
    assert havana_start.date() == date(2026, 3, 8)
    assert (havana_start.hour, havana_start.minute, havana_start.second) == (1, 0, 0)
    assert havana_start.astimezone(UTC).astimezone(havana) == havana_start
