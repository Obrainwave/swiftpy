from __future__ import annotations

from decimal import Decimal
from typing import assert_type

from swiftpy import Number
from swiftpy.helpers import Number as HelpersNumber
from swiftpy.support import Number as SupportNumber
from swiftpy.support.number import Number as DirectNumber
from swiftpy.support.number import Numeric


def _verify_v044_number_helpers_static_types() -> None:
    """Static type-checker contract for v0.4.4 Number formatting and parsing helpers."""
    assert Number is SupportNumber
    assert Number is HelpersNumber
    assert Number is DirectNumber

    assert_type(Number.default_locale(), str)
    assert_type(Number.default_currency(), str)
    assert_type(Number.use_locale("de"), None)
    assert_type(Number.use_currency("GBP"), None)
    Number.use_locale("en")
    Number.use_currency("USD")

    with Number.with_locale("fr"):
        assert_type(Number.default_locale(), str)
    with Number.with_currency("EUR"):
        assert_type(Number.default_currency(), str)

    assert_type(Number.format(100000), str)
    assert_type(Number.format(100000, precision=2), str)
    assert_type(Number.format(100000.123, max_precision=2, locale="de"), str)
    assert_type(Number.format(Decimal("100000.50"), precision=1, max_precision=3), str)

    assert_type(Number.currency(1000), str)
    assert_type(Number.currency(1000, in_="EUR", locale="de", precision=0), str)
    assert_type(Number.currency(Decimal("99.95"), in_="USD"), str)

    assert_type(Number.abbreviate(1000), str)
    assert_type(
        Number.abbreviate(1230000, precision=2, max_precision=2, locale="en"), str
    )
    assert_type(Number.for_humans(1000), str)
    assert_type(
        Number.for_humans(1230000, precision=2, abbreviate=True, locale="de"),
        str,
    )

    assert_type(Number.file_size(1024), str)
    assert_type(Number.file_size(1024 * 1024, precision=2, max_precision=3), str)

    assert_type(Number.trim(12), int)
    assert_type(Number.trim(12.30), int | float)
    assert_type(Number.trim(Decimal("12.30")), Decimal)
    num_union: Numeric = Decimal("12.30")
    assert_type(Number.trim(num_union), int | float | Decimal)

    assert_type(Number.parse("10,123"), float)
    assert_type(Number.parse("10,123", locale="en"), float)
    assert_type(Number.parse_int("10.123"), int)
    assert_type(Number.parse_int("10,123", locale="fr"), int)

    assert_type(Number.ordinal(21), str)
    assert_type(Number.ordinal(1, "fr"), str)
    assert_type(Number.ordinal(1, locale="fr"), str)

    assert_type(Number.spell(102), str)
    assert_type(Number.spell(102, locale="en", after=10, until=200), str)


def test_v044_number_helpers_typing_runtime_smoke() -> None:
    try:
        _verify_v044_number_helpers_static_types()
    finally:
        Number.use_locale("en")
        Number.use_currency("USD")
