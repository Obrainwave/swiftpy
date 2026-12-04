from __future__ import annotations

import asyncio
import decimal
import locale as stdlib_locale
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest

from swiftpy import Number, helpers, support
from swiftpy.support import number as number_module
from swiftpy.support.number import Number as DirectNumber


@pytest.fixture(autouse=True)
def _reset_number_defaults() -> Iterator[None]:
    Number.use_locale("en")
    Number.use_currency("USD")
    try:
        yield
    finally:
        Number.use_locale("en")
        Number.use_currency("USD")


def test_exports_and_isolation() -> None:
    assert Number is DirectNumber
    assert support.Number is DirectNumber
    assert helpers.Number is DirectNumber
    assert helpers.helper.Number is DirectNumber
    assert set(number_module.__all__) == {"Number", "Numeric"}

    before_locale = stdlib_locale.getlocale()
    before_ctx_prec = decimal.getcontext().prec
    assert Number.currency(1000, in_="EUR", locale="de") == "1.000,00 €"
    assert stdlib_locale.getlocale() == before_locale
    assert decimal.getcontext().prec == before_ctx_prec

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "from swiftpy.support.number import Number; "
                "assert 'swiftpy.core.application' not in sys.modules; "
                "assert 'swiftpy.database' not in sys.modules; "
                "assert Number.format(1000) == '1,000'"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0


def test_defaults_bootstrap_and_validation() -> None:
    assert Number.default_locale() == "en"
    assert Number.default_currency() == "USD"

    Number.use_locale("de")
    Number.use_currency("gbp")
    assert Number.default_locale() == "de"
    assert Number.default_currency() == "GBP"
    assert Number.format(100000) == "100.000"
    assert Number.currency(1000) == "1.000,00 £"
    assert Number.parse("10,123") == 10.123
    assert Number.parse_int("10,123") == 10
    assert Number.ordinal(2) == "2."

    Number.use_locale("en-GB")
    assert Number.default_locale() == "en-GB"

    with pytest.raises(TypeError):
        Number.use_locale(123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Number.use_currency(123)  # type: ignore[arg-type]
    for bad_locale in ("", "   ", "e", "en/US", "en..US", "english_toolongsubtag"):
        with pytest.raises(ValueError):
            Number.use_locale(bad_locale)
    for bad_currency in ("", "   ", "US", "EURO", "12A", "US$"):
        with pytest.raises(ValueError):
            Number.use_currency(bad_currency)


def test_context_managers_restore_on_exit_and_exception() -> None:
    assert Number.default_locale() == "en"
    assert Number.default_currency() == "USD"

    with Number.with_locale("de"), Number.with_currency("EUR"):
        assert Number.default_locale() == "de"
        assert Number.default_currency() == "EUR"
        assert Number.currency(1000) == "1.000,00 €"
        with Number.with_locale("fr"), Number.with_currency("JPY"):
            assert Number.default_locale() == "fr"
            assert Number.default_currency() == "JPY"
            assert Number.currency(1000) == "1 000 ¥"
        assert Number.default_locale() == "de"
        assert Number.default_currency() == "EUR"

    assert Number.default_locale() == "en"
    assert Number.default_currency() == "USD"

    with (
        pytest.raises(RuntimeError, match="boom"),
        Number.with_locale("de"),
        Number.with_currency("GBP"),
    ):
        raise RuntimeError("boom")

    assert Number.default_locale() == "en"
    assert Number.default_currency() == "USD"


def test_context_managers_nested_exception_and_default_independence() -> None:
    Number.use_locale("de")
    assert Number.default_locale() == "de"
    assert Number.default_currency() == "USD"

    Number.use_currency("GBP")
    assert Number.default_locale() == "de"
    assert Number.default_currency() == "GBP"

    # Explicit arguments always override configured defaults
    assert Number.currency(1000, in_="EUR", locale="en") == "€1,000.00"
    assert Number.format(1000.5, locale="en") == "1,000.5"

    with Number.with_locale("fr"):
        assert Number.default_locale() == "fr"
        assert Number.default_currency() == "GBP"
        with (
            pytest.raises(RuntimeError, match="inner-locale"),
            Number.with_locale("ja"),
        ):
            assert Number.default_locale() == "ja"
            raise RuntimeError("inner-locale")
        assert Number.default_locale() == "fr"

    with Number.with_currency("EUR"):
        assert Number.default_currency() == "EUR"
        assert Number.default_locale() == "de"
        with (
            pytest.raises(RuntimeError, match="inner-currency"),
            Number.with_currency("JPY"),
        ):
            assert Number.default_currency() == "JPY"
            raise RuntimeError("inner-currency")
        assert Number.default_currency() == "EUR"

    assert Number.default_locale() == "de"
    assert Number.default_currency() == "GBP"


def test_thread_context_isolation() -> None:
    cases = [
        ("en", "USD", "$1,000.00"),
        ("de", "EUR", "1.000,00 €"),
        ("fr", "EUR", "1 000,00 €"),
        ("de_CH", "CHF", "CHF 1'000.00"),
        ("ja", "JPY", "¥1,000"),
        ("en_IN", "INR", "₹1,00,000.00"),
    ]
    barrier = threading.Barrier(len(cases))

    def worker(idx: int) -> None:
        loc, cur, expected = cases[idx]
        amount = 100000 if loc == "en_IN" else 1000
        with Number.with_locale(loc), Number.with_currency(cur):
            barrier.wait(timeout=5.0)
            assert Number.default_locale() == loc
            assert Number.default_currency() == cur
            assert Number.currency(amount) == expected

    with ThreadPoolExecutor(max_workers=len(cases)) as pool:
        futures = [pool.submit(worker, i) for i in range(len(cases))]
        for fut in futures:
            fut.result()

    assert Number.default_locale() == "en"
    assert Number.default_currency() == "USD"


@pytest.mark.asyncio
async def test_async_task_context_isolation() -> None:
    cases = [
        ("en", "USD", "$1,000.00"),
        ("de", "EUR", "1.000,00 €"),
        ("fr", "EUR", "1 000,00 €"),
        ("de_CH", "CHF", "CHF 1'000.00"),
        ("ja", "JPY", "¥1,000"),
        ("en_IN", "INR", "₹1,00,000.00"),
    ]

    async def worker(idx: int) -> None:
        loc, cur, expected = cases[idx % len(cases)]
        amount = 100000 if loc == "en_IN" else 1000
        with Number.with_locale(loc), Number.with_currency(cur):
            assert Number.default_locale() == loc
            assert Number.default_currency() == cur
            await asyncio.sleep(0)
            assert Number.default_locale() == loc
            assert Number.default_currency() == cur
            assert Number.currency(amount) == expected

    await asyncio.gather(*(worker(i) for i in range(60)))
    assert Number.default_locale() == "en"
    assert Number.default_currency() == "USD"


@pytest.mark.asyncio
async def test_context_manager_cleanup_on_cancellation() -> None:
    started = asyncio.Event()

    async def cancellable() -> None:
        with Number.with_locale("de"), Number.with_currency("EUR"):
            started.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(cancellable())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert Number.default_locale() == "en"
    assert Number.default_currency() == "USD"


def test_format_examples_locales_and_precision() -> None:
    assert Number.format(100000) == "100,000"
    assert Number.format(100000, precision=2) == "100,000.00"
    assert Number.format(100000.123, max_precision=2) == "100,000.12"
    assert Number.format(100000, locale="de") == "100.000"

    assert Number.format(100000.1, precision=2, max_precision=4) == "100,000.10"
    assert Number.format(100000.12345, precision=2, max_precision=4) == "100,000.1235"
    assert Number.format(100000, precision=2, max_precision=4) == "100,000.00"
    assert Number.format(0.0001) == "0.0001"

    # Exact ROUND_HALF_UP and negative zero normalization
    assert Number.format(1.005, precision=2) == "1.01"
    assert Number.format(2.5, precision=0) == "3"
    assert Number.format(1.5, precision=0) == "2"
    assert Number.format(-0.0) == "0"
    assert Number.format(-0.001, precision=2) == "0.00"
    assert Number.format(Decimal("1e-7")) == "0.0000001"
    assert Number.format(Decimal("-123456.789"), precision=2) == "-123,456.79"

    # Diverse locales and fallback
    assert Number.format(100000, locale="en_IN") == "1,00,000"
    assert Number.format(1234567.89, locale="en_IN") == "12,34,567.89"
    assert Number.format(100000.5, locale="de_CH") == "100'000.5"
    assert Number.format(100000.5, locale="fr") == "100 000,5"
    assert Number.format(100000.5, locale="zh_Hans_CN") == "100,000.5"
    assert Number.format(100000, locale="eo") == "100,000"

    with pytest.raises(ValueError):
        Number.format(100, precision=3, max_precision=2)
    with pytest.raises(ValueError):
        Number.format(100, locale="")


def test_format_isolated_from_caller_decimal_context() -> None:
    with decimal.localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[decimal.Inexact] = True
        ctx.traps[decimal.Rounded] = True

        assert Number.format(Decimal("100000000.125"), precision=2) == "100,000,000.13"
        assert Number.abbreviate(Decimal(999999), precision=0) == "1M"
        assert Number.file_size(Decimal(1048575), precision=0) == "1 MB"
        assert Number.ordinal(Decimal(1001)) == "1,001st"
        assert ctx.prec == 2
        assert ctx.traps[decimal.Inexact] is True


def test_currency_examples_and_locales() -> None:
    assert Number.currency(1000) == "$1,000.00"
    assert Number.currency(1000, in_="EUR") == "€1,000.00"
    assert Number.currency(1000, in_="EUR", locale="de") == "1.000,00 €"
    assert Number.currency(1000, in_="EUR", locale="de", precision=0) == "1.000 €"

    assert Number.currency(1000, in_="JPY") == "¥1,000"
    assert Number.currency(1000, in_="JPY", precision=2) == "¥1,000.00"
    assert Number.currency(1000, in_="KWD") == "KD 1,000.000"
    assert Number.currency(1000, in_="CHF", locale="de_CH") == "CHF 1'000.00"
    assert Number.currency(1000, in_="CHF", locale="en") == "CHF 1,000.00"
    assert Number.currency(1000, in_="EUR", locale="nl") == "€ 1.000,00"
    assert Number.currency(1000, in_="BRL", locale="pt_BR") == "R$ 1.000,00"
    assert Number.currency(100000, in_="INR", locale="en_IN") == "₹1,00,000.00"
    assert Number.currency(1000, in_="NGN") == "₦1,000.00"
    assert Number.currency(1000, in_="eur") == "€1,000.00"
    assert Number.currency(1000, in_="XDR") == "XDR 1,000.00"

    assert Number.currency(-1000) == "-$1,000.00"
    assert Number.currency(-1000, in_="EUR", locale="de") == "-1.000,00 €"
    assert Number.currency(-0.001, precision=2) == "$0.00"

    with pytest.raises(ValueError):
        Number.currency(1000, in_="US")
    with pytest.raises(ValueError):
        Number.currency(1000, locale="")


def test_abbreviate_and_for_humans() -> None:
    assert Number.abbreviate(1000) == "1K"
    assert Number.abbreviate(489939) == "490K"
    assert Number.abbreviate(1230000, precision=2) == "1.23M"

    assert Number.for_humans(1000) == "1 thousand"
    assert Number.for_humans(489939) == "490 thousand"
    assert Number.for_humans(1230000, precision=2) == "1.23 million"
    assert Number.for_humans(1230000, precision=2, abbreviate=True) == "1.23M"

    # Boundary and tier promotion on rounding
    assert Number.abbreviate(0) == "0"
    assert Number.abbreviate(-0.0) == "0"
    assert Number.abbreviate(999) == "999"
    assert Number.abbreviate(999.9) == "1K"
    assert Number.abbreviate(999_999) == "1M"
    assert Number.for_humans(999_999) == "1 million"
    assert Number.abbreviate(999_999, precision=2) == "1.00M"
    assert Number.abbreviate(999_999.99, precision=0, max_precision=2) == "1M"
    assert Number.abbreviate(1_500_000_000, max_precision=2) == "1.5B"
    assert Number.for_humans(2_000_000_000_000) == "2 trillion"
    assert Number.for_humans(3_000_000_000_000_000) == "3 quadrillion"
    assert Number.abbreviate(10**18) == "1,000Q"
    assert Number.abbreviate(-1500, max_precision=1) == "-1.5K"
    assert Number.abbreviate(1230000, precision=2, locale="de") == "1,23M"


def test_file_size_and_abbreviate_rounding_boundaries() -> None:
    assert Number.file_size(1536, precision=0) == "2 KB"
    assert Number.file_size(1024**2 - 1, precision=0) == "1 MB"
    assert Number.abbreviate(1499, precision=0) == "1K"
    assert Number.abbreviate(1500, precision=0) == "2K"


def test_file_size() -> None:
    assert Number.file_size(1024) == "1 KB"
    assert Number.file_size(1024 * 1024) == "1 MB"
    assert Number.file_size(1024, precision=2) == "1.00 KB"

    assert Number.file_size(0) == "0 B"
    assert Number.file_size(-0.0) == "0 B"
    assert Number.file_size(-0.1) == "0 B"
    assert Number.file_size(1023) == "1023 B"
    assert Number.file_size(1023.9) == "1 KB"
    assert Number.file_size(1024**2 - 1) == "1 MB"
    assert Number.file_size(1536, max_precision=2) == "1.5 KB"
    assert Number.file_size(1024**3) == "1 GB"
    assert Number.file_size(1024**4) == "1 TB"
    assert Number.file_size(1024**5) == "1 PB"
    assert Number.file_size(1024**6) == "1 EB"
    assert Number.file_size(1024**7) == "1 ZB"
    assert Number.file_size(1024**8) == "1 YB"
    assert Number.file_size(1024**9) == "1024 YB"
    assert Number.file_size(-1024) == "-1 KB"


def test_trim() -> None:
    t1 = Number.trim(12.0)
    assert t1 == 12
    assert type(t1) is int

    t2 = Number.trim(12.30)
    assert t2 == 12.3
    assert type(t2) is float

    assert Number.trim(42) == 42
    assert type(Number.trim(-0.0)) is int
    assert Number.trim(-0.0) == 0

    d1 = Number.trim(Decimal("12.00"))
    assert d1 == Decimal(12)
    assert isinstance(d1, Decimal)
    assert str(d1) == "12"

    d2 = Number.trim(Decimal("1200.00"))
    assert d2 == Decimal(1200)
    assert str(d2) == "1200"

    d3 = Number.trim(Decimal("12.30"))
    assert d3 == Decimal("12.3")
    assert str(d3) == "12.3"

    d4 = Number.trim(Decimal("-0.00"))
    assert d4 == Decimal(0)
    assert str(d4) == "0"

    d5 = Number.trim(Decimal("1.2E+3"))
    assert d5 == Decimal(1200)
    assert str(d5) == "1200"


def test_parse_and_parse_int() -> None:
    assert Number.parse("10,123", locale="en") == 10123.0
    assert Number.parse("10,123", locale="fr") == 10.123

    assert Number.parse_int("10.123") == 10
    assert type(Number.parse_int("10.123")) is int
    assert Number.parse_int("10,123", locale="fr") == 10

    assert Number.parse("  -1,234.56  ") == -1234.56
    assert Number.parse("\u221210,123", locale="en") == -10123.0
    assert Number.parse("+42.5") == 42.5
    assert Number.parse(".5") == 0.5
    assert Number.parse("-0.0") == 0.0
    assert Number.parse("1\u202f000,5", locale="fr") == 1000.5
    assert Number.parse("1\u00a0000,5", locale="fr") == 1000.5
    assert Number.parse("1'000.5", locale="de_CH") == 1000.5
    assert Number.parse("1\u2019000.5", locale="de_CH") == 1000.5
    assert Number.parse("1,00,000.5", locale="en_IN") == 100000.5
    assert Number.parse("10.123,45", locale="de") == 10123.45

    assert Number.parse_int("-10.9") == -10
    assert Number.parse_int("9007199254740993") == 9007199254740993

    with pytest.raises(TypeError):
        Number.parse(123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Number.parse_int(123)  # type: ignore[arg-type]

    for bad in (
        "",
        "   ",
        "-",
        "+",
        ".",
        "10.",
        "abc",
        "10px",
        "10.1.2",
        "10,,123",
        ",123",
        "123,",
        "10,12",
        "1000,123",
        "1,00,000",
        "NaN",
        "Infinity",
        "1e5",
        "- 10",
        "1" + "0" * 1000,
    ):
        with pytest.raises(ValueError):
            Number.parse(bad, locale="en")

    with pytest.raises(ValueError):
        Number.parse("1" + "0" * 400, locale="en")
    with pytest.raises(ValueError):
        Number.parse("100,000", locale="en_IN")


def test_parse_additional_edge_cases() -> None:
    assert Number.parse("0") == 0.0
    assert Number.parse("-0") == 0.0
    assert Number.parse("1,234.00", locale="en") == 1234.0
    assert Number.parse("1.234,00", locale="de") == 1234.0
    assert Number.parse_int("0") == 0
    assert Number.parse_int("+10.9") == 10
    assert Number.parse_int("-10.9") == -10

    # Accounting parentheses, non-ASCII Unicode digits, and currency symbols are strictly rejected
    for unsupported in (
        "(1,000)",
        "(10)",
        "\u0661\u0660",
        "\uff11\uff10",
        "$1,000.00",
        "1.000,00 €",
    ):
        with pytest.raises(ValueError):
            Number.parse(unsupported)
        with pytest.raises(ValueError):
            Number.parse_int(unsupported)


def test_ordinal() -> None:
    assert Number.ordinal(1) == "1st"
    assert Number.ordinal(2) == "2nd"
    assert Number.ordinal(21) == "21st"

    assert Number.ordinal(0) == "0th"
    assert Number.ordinal(3) == "3rd"
    assert Number.ordinal(4) == "4th"
    assert Number.ordinal(11) == "11th"
    assert Number.ordinal(12) == "12th"
    assert Number.ordinal(13) == "13th"
    assert Number.ordinal(22) == "22nd"
    assert Number.ordinal(23) == "23rd"
    assert Number.ordinal(101) == "101st"
    assert Number.ordinal(111) == "111th"
    assert Number.ordinal(112) == "112th"
    assert Number.ordinal(113) == "113th"
    assert Number.ordinal(1000) == "1,000th"
    assert Number.ordinal(-1) == "-1st"
    assert Number.ordinal(-11) == "-11th"
    assert Number.ordinal(21.0) == "21st"
    assert Number.ordinal(Decimal("2.0")) == "2nd"

    assert Number.ordinal(1, locale="de") == "1."
    assert Number.ordinal(1, locale="fr") == "1er"
    assert Number.ordinal(2, locale="fr") == "2e"
    assert Number.ordinal(1, locale="es") == "1º"
    assert Number.ordinal(1, locale="it") == "1º"
    assert Number.ordinal(1, locale="pt") == "1º"
    assert Number.ordinal(1, locale="nl") == "1e"
    assert Number.ordinal(1, locale="sv") == "1:a"
    assert Number.ordinal(3, locale="sv") == "3:e"
    assert Number.ordinal(1, locale="ja") == "第1"
    assert Number.ordinal(-1, locale="ja") == "-第1"
    assert Number.ordinal(-1, locale="zh") == "-第1"
    assert Number.ordinal(1, "fr") == "1er"

    with pytest.raises(ValueError):
        Number.ordinal(1.5)


def test_spell() -> None:
    assert Number.spell(102) == "one hundred and two"
    assert Number.spell(0) == "zero"
    assert Number.spell(-0.0) == "zero"
    assert Number.spell(19) == "nineteen"
    assert Number.spell(42) == "forty-two"
    assert Number.spell(100) == "one hundred"
    assert Number.spell(1000) == "one thousand"
    assert Number.spell(1002) == "one thousand and two"
    assert Number.spell(1102) == "one thousand one hundred and two"
    assert Number.spell(1_000_005) == "one million and five"
    assert (
        Number.spell(1_234_567)
        == "one million two hundred and thirty-four thousand five hundred and sixty-seven"
    )
    assert Number.spell(-42) == "minus forty-two"
    assert Number.spell(3.14) == "three point one four"
    assert Number.spell(0.05) == "zero point zero five"
    assert Number.spell(12.0) == "twelve"

    # Thresholds
    assert Number.spell(10, after=10) == "10"
    assert Number.spell(11, after=10) == "eleven"
    assert Number.spell(10, until=10) == "10"
    assert Number.spell(9, until=10) == "nine"

    with pytest.raises(ValueError):
        Number.spell(102, locale="fr")
    with pytest.raises(ValueError):
        Number.spell(5, locale="fr", after=10)
    with pytest.raises(ValueError):
        Number.spell(10**36)


class _IntLike:
    def __int__(self) -> int:
        return 10


class _FloatLike:
    def __float__(self) -> float:
        return 10.5


class _WeirdStrFloat(float):
    def __str__(self) -> str:
        return "not-a-float"


def test_float_subclass_custom_str_and_security_length_guards() -> None:
    weird = _WeirdStrFloat(1.5)
    assert Number.format(weird) == "1.5"
    assert Number.currency(weird) == "$1.50"
    assert Number.trim(_WeirdStrFloat(12.0)) == 12

    # Raw input length caps run before .strip() / regex matching
    with pytest.raises(ValueError):
        Number.use_locale("en" + "_aa" * 50)
    with pytest.raises(ValueError):
        Number.use_locale("de_DE.UTF-8")
    with pytest.raises(ValueError):
        Number.format(1000, locale=" " * 100 + "en")
    with pytest.raises(ValueError):
        Number.currency(1000, in_=" " * 100 + "EUR")
    with pytest.raises(ValueError):
        Number.parse(" " * 1_500 + "1")
    with pytest.raises(ValueError):
        Number.parse_int(" " * 1_500 + "1")


def test_rejects_invalid_numeric_input_types_consistently() -> None:
    bad_types: tuple[Any, ...] = (
        True,
        False,
        None,
        1 + 2j,
        "100",
        "12.34",
        _IntLike(),
        _FloatLike(),
    )
    for bad_type in bad_types:
        for fn in (
            Number.format,
            Number.currency,
            Number.abbreviate,
            Number.for_humans,
            Number.file_size,
            Number.trim,
            Number.ordinal,
            Number.spell,
        ):
            with pytest.raises(TypeError):
                fn(bad_type)


def test_rejects_invalid_configuration_argument_types() -> None:
    with pytest.raises(TypeError):
        Number.format(100, locale=123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Number.currency(100, in_=123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Number.currency(100, locale=123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Number.for_humans(1000, abbreviate=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Number.for_humans(1000, max_precision="2")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Number.spell(10, after=True)
    with pytest.raises(TypeError):
        Number.spell(10, until="10")  # type: ignore[arg-type]


def test_rejects_non_finite_and_oversized_numbers() -> None:
    bad_nums: tuple[Any, ...] = (
        float("nan"),
        float("inf"),
        float("-inf"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("1e5000"),
        Decimal("0." + "0" * 2000),
        10**1001,
        10**5000,
    )
    for bad_num in bad_nums:
        for fn in (
            Number.format,
            Number.currency,
            Number.abbreviate,
            Number.for_humans,
            Number.file_size,
            Number.trim,
            Number.ordinal,
            Number.spell,
        ):
            with pytest.raises(ValueError):
                fn(bad_num)


def test_precision_bounds_validation() -> None:
    with pytest.raises(TypeError):
        Number.format(10, precision=True)
    with pytest.raises(TypeError):
        Number.format(10, precision=1.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Number.format(10, precision=-1)
    with pytest.raises(ValueError):
        Number.format(10, precision=101)
    with pytest.raises(ValueError):
        Number.currency(10, precision=101)
    with pytest.raises(ValueError):
        Number.abbreviate(10, max_precision=101)
    with pytest.raises(ValueError):
        Number.abbreviate(10, precision=2, max_precision=1)
    with pytest.raises(ValueError):
        Number.file_size(10, precision=2, max_precision=1)
