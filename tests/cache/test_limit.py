from __future__ import annotations

from typing import Any

import pytest

from swiftpy import Limit, Unlimited


def test_limit_defaults_and_factory_methods() -> None:
    default_limit = Limit()
    assert default_limit.key == ""
    assert default_limit.max_attempts == 60
    assert default_limit.decay_seconds == 60.0
    assert default_limit.is_unlimited is False
    assert repr(default_limit) == "Limit(key='', max_attempts=60, decay_seconds=60.0)"

    assert Limit.per_second(5) == Limit(max_attempts=5, decay_seconds=1.0)
    assert Limit.per_second(5, 3) == Limit(max_attempts=5, decay_seconds=3.0)
    assert Limit.per_minute(12) == Limit(max_attempts=12, decay_seconds=60.0)
    assert Limit.per_minute(12, 2.5) == Limit(max_attempts=12, decay_seconds=150.0)
    assert Limit.per_minutes(5, 100) == Limit(max_attempts=100, decay_seconds=300.0)
    assert Limit.per_hour(1000) == Limit(max_attempts=1000, decay_seconds=3600.0)
    assert Limit.per_hour(1000, 2) == Limit(max_attempts=1000, decay_seconds=7200.0)
    assert Limit.per_hours(3, 500) == Limit(max_attempts=500, decay_seconds=10800.0)
    assert Limit.per_day(5000) == Limit(max_attempts=5000, decay_seconds=86400.0)
    assert Limit.per_day(5000, 2) == Limit(max_attempts=5000, decay_seconds=172800.0)
    assert Limit.per_days(7, 10000) == Limit(max_attempts=10000, decay_seconds=604800.0)


def test_limit_by_and_unlimited() -> None:
    limited = Limit.per_minute(100)
    returned = limited.by("tenant:42")
    assert returned is limited
    assert limited.key == "tenant:42"

    int_keyed = Limit.per_second(3).by(99)
    assert int_keyed.key == "99"

    unlimited = Limit.none()
    assert isinstance(unlimited, Unlimited)
    assert isinstance(unlimited, Limit)
    assert unlimited.is_unlimited is True
    assert unlimited.key == ""
    assert unlimited.by("user:7").key == "user:7"
    assert repr(unlimited) == "Unlimited(key='user:7')"
    assert unlimited != Limit(key="user:7")


def test_limit_validation_errors() -> None:
    bad_key: Any = True
    bad_decay: Any = True

    with pytest.raises(TypeError, match="str or int"):
        Limit(key=bad_key)

    with pytest.raises(TypeError, match="int or float"):
        Limit.per_minutes(bad_decay, 10)

    with pytest.raises(ValueError, match="finite positive"):
        Limit.per_minutes(0, 10)

    with pytest.raises(ValueError, match="finite positive"):
        Limit.per_hours(float("inf"), 10)

    with pytest.raises(ValueError, match="between 0 and"):
        Limit.per_minute(-1)

    with pytest.raises(ValueError, match="finite number"):
        Limit.per_second(10, 0)


@pytest.mark.parametrize(
    ("attempts", "exc_type"),
    [
        (True, TypeError),
        (False, TypeError),
        (1.5, TypeError),
        ("10", TypeError),
        (-1, ValueError),
    ],
)
def test_limit_rejects_invalid_max_attempts(
    attempts: Any, exc_type: type[Exception]
) -> None:
    with pytest.raises(exc_type):
        Limit(max_attempts=attempts)


def test_limit_zero_max_attempts_is_allowed() -> None:
    zero = Limit(max_attempts=0)
    assert zero.max_attempts == 0
    assert zero.is_unlimited is False


@pytest.mark.parametrize(
    ("decay", "exc_type"),
    [
        (0, ValueError),
        (-0.0, ValueError),
        (-1, ValueError),
        (float("inf"), ValueError),
        (float("-inf"), ValueError),
        (float("nan"), ValueError),
        (True, TypeError),
        (False, TypeError),
        ("60", TypeError),
    ],
)
def test_limit_rejects_invalid_decay(
    decay: Any, exc_type: type[Exception]
) -> None:
    with pytest.raises(exc_type):
        Limit(max_attempts=10, decay_seconds=decay)


@pytest.mark.parametrize(
    ("factory_name", "value", "exc_type"),
    [
        ("per_minutes", 0, ValueError),
        ("per_minutes", -1, ValueError),
        ("per_minutes", float("inf"), ValueError),
        ("per_minutes", float("-inf"), ValueError),
        ("per_minutes", float("nan"), ValueError),
        ("per_minutes", True, TypeError),
        ("per_minutes", False, TypeError),
        ("per_minutes", "5", TypeError),
        ("per_hours", 0, ValueError),
        ("per_hours", -2, ValueError),
        ("per_hours", float("nan"), ValueError),
        ("per_hours", True, TypeError),
        ("per_hours", False, TypeError),
        ("per_days", 0, ValueError),
        ("per_days", -1, ValueError),
        ("per_days", float("-inf"), ValueError),
        ("per_days", True, TypeError),
        ("per_days", False, TypeError),
        ("per_second", False, TypeError),
        ("per_minute", True, TypeError),
        ("per_hour", False, TypeError),
        ("per_day", True, TypeError),
    ],
)
def test_limit_factory_rejects_invalid_multipliers_and_booleans(
    factory_name: str,
    value: Any,
    exc_type: type[Exception],
) -> None:
    factory = getattr(Limit, factory_name)
    if factory_name in {"per_minutes", "per_hours", "per_days"}:
        with pytest.raises(exc_type):
            factory(value, 10)
    else:
        with pytest.raises(exc_type):
            factory(10, value)


def test_limit_fractional_multiplier_conversion() -> None:
    fractional = Limit.per_minutes(1.5, 10)
    assert fractional.max_attempts == 10
    assert fractional.decay_seconds == 90.0


def test_limit_key_handling() -> None:
    assert Limit("").key == ""
    assert Limit(max_attempts=5).by(0).key == "0"
    assert Limit(max_attempts=5).by(-5).key == "-5"

    bad_keys: list[Any] = [True, False, None, 1.5, ["a"]]
    for bad in bad_keys:
        with pytest.raises(TypeError, match="str or int"):
            Limit(key=bad)
        with pytest.raises(TypeError, match="str or int"):
            Limit.per_minute(5).by(bad)


def test_unlimited_repeated_by_and_immutability() -> None:
    first = Limit.none()
    second = Limit.none()
    assert first is not second

    chained = first.by("tenant:1").by("tenant:2").by(0)
    assert chained is first
    assert first.key == "0"
    assert isinstance(first, Unlimited)
    assert first.is_unlimited is True
    assert second.key == ""
    assert second.is_unlimited is True


def test_limit_equality_and_inequality() -> None:
    assert Limit("k", 10, 60) == Limit("k", 10, 60.0)
    assert Limit("a", 10, 60) != Limit("b", 10, 60)
    assert Limit("a", 10, 60) != Limit("a", 20, 60)
    assert Limit("a", 10, 60) != Limit("a", 10, 120)
    assert Limit() != "not-a-limit"

    assert Limit.none() == Limit.none()
    assert Limit.none() == Unlimited()
    assert Limit.none().by("x") == Unlimited("x")
    assert Limit.none().by("x") != Limit.none().by("y")
    assert Unlimited("x") != Limit("x", Limit.none().max_attempts, Limit.none().decay_seconds)


def test_unlimited_inherited_factories_return_bounded_limits() -> None:
    assert Unlimited.per_second(5) == Limit.per_second(5)
    assert Unlimited.per_minute(10) == Limit.per_minute(10)
    assert Unlimited.per_minutes(3, 15) == Limit.per_minutes(3, 15)
    assert Unlimited.per_hour(100) == Limit.per_hour(100)
    assert Unlimited.per_hours(2, 50) == Limit.per_hours(2, 50)
    assert Unlimited.per_day(500) == Limit.per_day(500)
    assert Unlimited.per_days(7, 1000) == Limit.per_days(7, 1000)
    assert Unlimited.per_minute(10).is_unlimited is False
    assert type(Unlimited.per_minute(10)) is Limit
    assert isinstance(Unlimited.none(), Unlimited)
