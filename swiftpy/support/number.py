"""
Number formatting, parsing, scaling, and localization helpers for SwiftPY.

Provides the zero-dependency, stdlib-only ``Number`` facade with pure-Python
CLDR-derived locale and ISO-4217 currency registries, ``Decimal``-backed
``ROUND_HALF_UP`` rounding, and task-isolated ``ContextVar`` locale/currency
scoping for concurrent ASGI applications.
"""

from __future__ import annotations

import math
import re
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, DefaultContext, localcontext
from typing import Final, Literal, overload

type Numeric = int | float | Decimal

_DEFAULT_LOCALE: Final[str] = "en"
_DEFAULT_CURRENCY: Final[str] = "USD"
_MAX_PRECISION: Final[int] = 100
_MAX_EXPONENT: Final[int] = 1_000
_MAX_PARSE_LENGTH: Final[int] = 1_000
_MAX_LOCALE_LENGTH: Final[int] = 64
_MAX_CURRENCY_LENGTH: Final[int] = 16

_QUANTUMS: Final[tuple[Decimal, ...]] = tuple(
    Decimal((0, (1,), -places)) for places in range(_MAX_PRECISION + 1)
)

_LOCALE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z]{2,3}(?:[_-][A-Za-z0-9]{2,8})*$"
)
_CURRENCY_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]{3}$")

_global_locale: str = _DEFAULT_LOCALE
_global_currency: str = _DEFAULT_CURRENCY
_scoped_locale: ContextVar[str | None] = ContextVar(
    "swiftpy_number_locale", default=None
)
_scoped_currency: ContextVar[str | None] = ContextVar(
    "swiftpy_number_currency", default=None
)


@dataclass(frozen=True, slots=True)
class _LocaleSpec:
    decimal_sep: str
    group_sep: str
    primary_group: int = 3
    secondary_group: int = 3
    currency_position: Literal["prefix", "suffix"] = "prefix"
    currency_space: bool = False
    ordinal_style: str = "en"


@dataclass(frozen=True, slots=True)
class _CurrencySpec:
    symbol: str
    minor_units: int = 2
    requires_space: bool = False


_TECHNICAL_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep="",
)

_EN_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep=",",
    currency_position="prefix",
    currency_space=False,
    ordinal_style="en",
)
_INDIAN_EN_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep=",",
    primary_group=3,
    secondary_group=2,
    currency_position="prefix",
    currency_space=False,
    ordinal_style="en",
)
_DE_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=".",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="de",
)
_SWISS_DE_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep="'",
    currency_position="prefix",
    currency_space=True,
    ordinal_style="de",
)
_SWISS_FR_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep="'",
    currency_position="prefix",
    currency_space=True,
    ordinal_style="fr",
)
_SWISS_IT_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep="'",
    currency_position="prefix",
    currency_space=True,
    ordinal_style="it",
)
_NL_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=".",
    currency_position="prefix",
    currency_space=True,
    ordinal_style="nl",
)
_NL_BE_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=".",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="nl",
)
_ES_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=".",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="es",
)
_ES_AMERICAS_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep=",",
    currency_position="prefix",
    currency_space=False,
    ordinal_style="es",
)
_IT_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=".",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="it",
)
_PT_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=" ",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="pt",
)
_PT_BR_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=".",
    currency_position="prefix",
    currency_space=True,
    ordinal_style="pt",
)
_FR_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=" ",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="fr",
)
_SPACE_DOT_ORDINAL_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=" ",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="de",
)
_SV_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=",",
    group_sep=" ",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="sv",
)
_CJK_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep=",",
    currency_position="prefix",
    currency_space=False,
    ordinal_style="cjk",
)
_AR_SPEC: Final[_LocaleSpec] = _LocaleSpec(
    decimal_sep=".",
    group_sep=",",
    currency_position="suffix",
    currency_space=True,
    ordinal_style="en",
)

_LOCALE_SPECS: Final[dict[str, _LocaleSpec]] = {
    "en": _EN_SPEC,
    "en_US": _EN_SPEC,
    "en_GB": _EN_SPEC,
    "en_AU": _EN_SPEC,
    "en_CA": _EN_SPEC,
    "en_NZ": _EN_SPEC,
    "en_IE": _EN_SPEC,
    "en_NG": _EN_SPEC,
    "en_KE": _EN_SPEC,
    "en_GH": _EN_SPEC,
    "en_ZA": _EN_SPEC,
    "en_SG": _EN_SPEC,
    "en_PH": _EN_SPEC,
    "en_HK": _EN_SPEC,
    "en_IN": _INDIAN_EN_SPEC,
    "de": _DE_SPEC,
    "de_DE": _DE_SPEC,
    "de_AT": _DE_SPEC,
    "de_CH": _SWISS_DE_SPEC,
    "fr_CH": _SWISS_FR_SPEC,
    "it_CH": _SWISS_IT_SPEC,
    "nl": _NL_SPEC,
    "nl_NL": _NL_SPEC,
    "nl_BE": _NL_BE_SPEC,
    "es": _ES_SPEC,
    "es_ES": _ES_SPEC,
    "es_MX": _ES_AMERICAS_SPEC,
    "es_US": _ES_AMERICAS_SPEC,
    "it": _IT_SPEC,
    "it_IT": _IT_SPEC,
    "pt": _PT_SPEC,
    "pt_PT": _PT_SPEC,
    "pt_BR": _PT_BR_SPEC,
    "da": _DE_SPEC,
    "el": _DE_SPEC,
    "id": _DE_SPEC,
    "ro": _DE_SPEC,
    "tr": _DE_SPEC,
    "vi": _DE_SPEC,
    "hr": _DE_SPEC,
    "sr": _DE_SPEC,
    "sl": _DE_SPEC,
    "is": _DE_SPEC,
    "fr": _FR_SPEC,
    "fr_FR": _FR_SPEC,
    "fr_BE": _FR_SPEC,
    "fr_CA": _FR_SPEC,
    "pl": _SPACE_DOT_ORDINAL_SPEC,
    "ru": _SPACE_DOT_ORDINAL_SPEC,
    "uk": _SPACE_DOT_ORDINAL_SPEC,
    "cs": _SPACE_DOT_ORDINAL_SPEC,
    "sk": _SPACE_DOT_ORDINAL_SPEC,
    "sv": _SV_SPEC,
    "fi": _SPACE_DOT_ORDINAL_SPEC,
    "nb": _SPACE_DOT_ORDINAL_SPEC,
    "no": _SPACE_DOT_ORDINAL_SPEC,
    "hu": _SPACE_DOT_ORDINAL_SPEC,
    "bg": _SPACE_DOT_ORDINAL_SPEC,
    "et": _SPACE_DOT_ORDINAL_SPEC,
    "lv": _SPACE_DOT_ORDINAL_SPEC,
    "lt": _SPACE_DOT_ORDINAL_SPEC,
    "ja": _CJK_SPEC,
    "zh": _CJK_SPEC,
    "zh_CN": _CJK_SPEC,
    "zh_TW": _CJK_SPEC,
    "ko": _EN_SPEC,
    "hi": _INDIAN_EN_SPEC,
    "th": _EN_SPEC,
    "ms": _EN_SPEC,
    "he": _EN_SPEC,
    "sw": _EN_SPEC,
    "af": _EN_SPEC,
    "ga": _EN_SPEC,
    "ar": _AR_SPEC,
    "ar_SA": _AR_SPEC,
    "ar_AE": _AR_SPEC,
    "ar_EG": _AR_SPEC,
}

_CURRENCY_SPECS: Final[dict[str, _CurrencySpec]] = {
    "USD": _CurrencySpec("$", 2),
    "EUR": _CurrencySpec("€", 2),
    "GBP": _CurrencySpec("£", 2),
    "JPY": _CurrencySpec("¥", 0),
    "CNY": _CurrencySpec("CN¥", 2),
    "KRW": _CurrencySpec("₩", 0),
    "INR": _CurrencySpec("₹", 2),
    "NGN": _CurrencySpec("₦", 2),
    "CHF": _CurrencySpec("CHF", 2, requires_space=True),
    "CAD": _CurrencySpec("CA$", 2),
    "AUD": _CurrencySpec("A$", 2),
    "NZD": _CurrencySpec("NZ$", 2),
    "HKD": _CurrencySpec("HK$", 2),
    "SGD": _CurrencySpec("S$", 2),
    "BRL": _CurrencySpec("R$", 2),
    "MXN": _CurrencySpec("MX$", 2),
    "ZAR": _CurrencySpec("R", 2, requires_space=True),
    "GHS": _CurrencySpec("GH₵", 2),
    "KES": _CurrencySpec("KSh", 2, requires_space=True),
    "EGP": _CurrencySpec("E£", 2),
    "AED": _CurrencySpec("AED", 2, requires_space=True),
    "SAR": _CurrencySpec("SAR", 2, requires_space=True),
    "TRY": _CurrencySpec("₺", 2),
    "PLN": _CurrencySpec("zł", 2, requires_space=True),
    "SEK": _CurrencySpec("kr", 2, requires_space=True),
    "NOK": _CurrencySpec("kr", 2, requires_space=True),
    "DKK": _CurrencySpec("kr", 2, requires_space=True),
    "CZK": _CurrencySpec("Kč", 2, requires_space=True),
    "HUF": _CurrencySpec("Ft", 2, requires_space=True),
    "RUB": _CurrencySpec("₽", 2),
    "UAH": _CurrencySpec("₴", 2),
    "ILS": _CurrencySpec("₪", 2),
    "THB": _CurrencySpec("฿", 2),
    "VND": _CurrencySpec("₫", 0),
    "IDR": _CurrencySpec("Rp", 2, requires_space=True),
    "MYR": _CurrencySpec("RM", 2, requires_space=True),
    "PHP": _CurrencySpec("₱", 2),
    "PKR": _CurrencySpec("Rs", 2, requires_space=True),
    "BDT": _CurrencySpec("৳", 2),
    "TWD": _CurrencySpec("NT$", 2),
    "KWD": _CurrencySpec("KD", 3, requires_space=True),
    "BHD": _CurrencySpec("BD", 3, requires_space=True),
    "OMR": _CurrencySpec("OMR", 3, requires_space=True),
    "JOD": _CurrencySpec("JOD", 3, requires_space=True),
    "TND": _CurrencySpec("DT", 3, requires_space=True),
    "CLP": _CurrencySpec("CLP$", 0),
    "COP": _CurrencySpec("COL$", 2),
    "ARS": _CurrencySpec("ARS$", 2),
    "PEN": _CurrencySpec("S/", 2, requires_space=True),
    "XOF": _CurrencySpec("CFA", 0, requires_space=True),
    "XAF": _CurrencySpec("CFA", 0, requires_space=True),
}

_HUMAN_TIERS: Final[tuple[tuple[int, str, str], ...]] = (
    (0, "", ""),
    (3, "K", " thousand"),
    (6, "M", " million"),
    (9, "B", " billion"),
    (12, "T", " trillion"),
    (15, "Q", " quadrillion"),
)

_HUMAN_TIER_THRESHOLDS: Final[tuple[Decimal, ...]] = tuple(
    Decimal(10**exp) for exp, _short, _long in _HUMAN_TIERS
)

_FILE_SIZE_UNITS: Final[tuple[str, ...]] = (
    "B",
    "KB",
    "MB",
    "GB",
    "TB",
    "PB",
    "EB",
    "ZB",
    "YB",
)

_FILE_SIZE_DIVISORS: Final[tuple[Decimal, ...]] = tuple(
    Decimal(1024**idx) for idx in range(len(_FILE_SIZE_UNITS))
)

_ONES: Final[tuple[str, ...]] = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)

_TENS: Final[tuple[str, ...]] = (
    "",
    "",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
)

_SCALE_NAMES: Final[tuple[str, ...]] = (
    "",
    "thousand",
    "million",
    "billion",
    "trillion",
    "quadrillion",
    "quintillion",
    "sextillion",
    "septillion",
    "octillion",
    "nonillion",
    "decillion",
)

_DIGIT_WORDS: Final[dict[str, str]] = {
    "0": "zero",
    "1": "one",
    "2": "two",
    "3": "three",
    "4": "four",
    "5": "five",
    "6": "six",
    "7": "seven",
    "8": "eight",
    "9": "nine",
}


def _normalize_locale_tag(locale: object, *, method: str) -> str:
    if not isinstance(locale, str):
        raise TypeError(
            f"Number.{method}() expects locale to be a str, got {type(locale).__name__}."
        )
    if len(locale) > _MAX_LOCALE_LENGTH:
        raise ValueError(
            f"Locale tag exceeds maximum supported length of {_MAX_LOCALE_LENGTH} in Number.{method}()."
        )
    trimmed = locale.strip()
    if not _LOCALE_RE.fullmatch(trimmed):
        raise ValueError(f"Invalid locale tag {locale!r} in Number.{method}().")
    return trimmed


def _resolve_locale_spec(locale_tag: str) -> _LocaleSpec:
    direct = _LOCALE_SPECS.get(locale_tag)
    if direct is not None:
        return direct
    parts = locale_tag.replace("-", "_").split("_")
    lang = parts[0].lower()
    for part in parts[1:]:
        if len(part) == 2 and part.isalpha():
            candidate = f"{lang}_{part.upper()}"
            if candidate in _LOCALE_SPECS:
                return _LOCALE_SPECS[candidate]
    return _LOCALE_SPECS.get(lang, _EN_SPEC)


def _normalize_currency_code(currency: object, *, method: str) -> str:
    if not isinstance(currency, str):
        raise TypeError(
            f"Number.{method}() expects currency code to be a str, got {type(currency).__name__}."
        )
    if len(currency) > _MAX_CURRENCY_LENGTH:
        raise ValueError(
            f"Currency code exceeds maximum supported length of {_MAX_CURRENCY_LENGTH} in Number.{method}()."
        )
    trimmed = currency.strip()
    if not _CURRENCY_RE.fullmatch(trimmed):
        raise ValueError(
            f"Invalid ISO-4217 currency code {currency!r} in Number.{method}()."
        )
    return trimmed.upper()


def _resolve_currency_spec(code: str) -> _CurrencySpec:
    spec = _CURRENCY_SPECS.get(code)
    if spec is not None:
        return spec
    return _CurrencySpec(symbol=code, minor_units=2, requires_space=True)


def _to_decimal(number: object, *, method: str) -> Decimal:
    if isinstance(number, bool):
        raise TypeError(
            f"Number.{method}() does not accept bool; expected int, float, or Decimal."
        )
    if isinstance(number, Decimal):
        if not number.is_finite():
            raise ValueError(
                f"Number.{method}() requires a finite number, got {number!r}."
            )
        tup = number.as_tuple()
        exp = int(tup.exponent)
        if abs(exp) > _MAX_EXPONENT or (
            not number.is_zero() and abs(number.adjusted()) > _MAX_EXPONENT
        ):
            raise ValueError(
                f"Numeric exponent exceeds supported bounds in Number.{method}()."
            )
        return Decimal(0) if number.is_zero() else number
    if isinstance(number, int):
        # 2**3330 > 10**1002 > 10**(_MAX_EXPONENT + 1), rejecting huge ints before str/Decimal allocation.
        if number.bit_length() > 3330:
            raise ValueError(
                f"Numeric magnitude exceeds supported bounds in Number.{method}()."
            )
        d = Decimal(number)
        if not d.is_zero() and abs(d.adjusted()) > _MAX_EXPONENT:
            raise ValueError(
                f"Numeric magnitude exceeds supported bounds in Number.{method}()."
            )
        return d
    if isinstance(number, float):
        if not math.isfinite(number):
            raise ValueError(
                f"Number.{method}() requires a finite number, got {number!r}."
            )
        if number == 0.0:
            return Decimal(0)
        d = Decimal(float.__repr__(number))
        if not d.is_zero() and abs(d.adjusted()) > _MAX_EXPONENT:
            raise ValueError(
                f"Numeric magnitude exceeds supported bounds in Number.{method}()."
            )
        return Decimal(0) if d.is_zero() else d
    raise TypeError(
        f"Number.{method}() expects int, float, or Decimal, got {type(number).__name__}."
    )


def _validate_precision(
    value: object,
    *,
    name: str,
    method: str,
    allow_none: bool = True,
) -> int | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(
            f"Number.{method}() expects {name} to be an int"
            + (" or None" if allow_none else "")
            + f", got {type(value).__name__}."
        )
    if value < 0 or value > _MAX_PRECISION:
        raise ValueError(
            f"Number.{method}() expects {name} between 0 and {_MAX_PRECISION}, got {value}."
        )
    return value


def _validate_required_precision(value: object, *, name: str, method: str) -> int:
    resolved = _validate_precision(value, name=name, method=method, allow_none=False)
    if resolved is None:  # pragma: no cover - guarded by allow_none=False
        raise TypeError(f"Number.{method}() expects {name} to be an int.")
    return resolved


def _quantize_decimal(d: Decimal, places: int) -> Decimal:
    digit_count = len(d.as_tuple().digits)
    adjusted_abs = abs(d.adjusted()) if not d.is_zero() else 0
    quantum = _QUANTUMS[places]
    with localcontext(DefaultContext) as ctx:
        ctx.prec = max(28, digit_count + places + adjusted_abs + 16)
        ctx.rounding = ROUND_HALF_UP
        quantized = d.quantize(quantum)
    if quantized.is_zero():
        return Decimal((0, (0,), -places)) if places > 0 else Decimal(0)
    return quantized


def _strip_decimal_trailing_zeros(d: Decimal) -> Decimal:
    if d.is_zero():
        return Decimal(0)
    tup = d.as_tuple()
    exp = int(tup.exponent)
    digits = list(tup.digits)
    if exp >= 0:
        if exp > 0:
            digits.extend([0] * exp)
        return Decimal((tup.sign, tuple(digits), 0))
    while exp < 0 and digits and digits[-1] == 0:
        digits.pop()
        exp += 1
    if not digits:
        return Decimal(0)
    return Decimal((tup.sign, tuple(digits), exp))


def _split_decimal_parts(d: Decimal) -> tuple[bool, str, str]:
    is_negative = d.is_signed() and not d.is_zero()
    plain = f"{d.copy_abs():f}"
    int_digits, sep, frac_digits = plain.partition(".")
    if not sep:
        return is_negative, int_digits, ""
    return is_negative, int_digits, frac_digits


def _format_grouped_digits(int_digits: str, spec: _LocaleSpec) -> str:
    if not spec.group_sep or len(int_digits) <= spec.primary_group:
        return int_digits
    primary = spec.primary_group
    secondary = spec.secondary_group
    chunks: list[str] = [int_digits[-primary:]]
    pos = len(int_digits) - primary
    while pos > 0:
        start = max(0, pos - secondary)
        chunks.append(int_digits[start:pos])
        pos = start
    chunks.reverse()
    return spec.group_sep.join(chunks)


def _format_prequantized_decimal(
    working: Decimal,
    min_frac: int,
    spec: _LocaleSpec,
) -> str:
    is_negative, int_digits, frac_digits = _split_decimal_parts(working)
    if len(frac_digits) < min_frac:
        frac_digits = frac_digits.ljust(min_frac, "0")

    sign_str = "-" if is_negative else ""
    grouped_int = _format_grouped_digits(int_digits, spec)
    if frac_digits:
        return f"{sign_str}{grouped_int}{spec.decimal_sep}{frac_digits}"
    return f"{sign_str}{grouped_int}"


def _format_decimal_with_spec(
    d: Decimal,
    precision: int | None,
    max_precision: int | None,
    spec: _LocaleSpec,
) -> str:
    if (
        precision is not None
        and max_precision is not None
        and max_precision < precision
    ):
        raise ValueError("max_precision cannot be less than precision.")

    if precision is None and max_precision is None:
        working = _strip_decimal_trailing_zeros(d)
        min_frac = 0
    elif precision is not None and max_precision is None:
        working = _quantize_decimal(d, precision)
        min_frac = precision
    elif precision is None and max_precision is not None:
        working = _strip_decimal_trailing_zeros(_quantize_decimal(d, max_precision))
        min_frac = 0
    else:
        assert precision is not None and max_precision is not None
        working = _strip_decimal_trailing_zeros(_quantize_decimal(d, max_precision))
        min_frac = precision

    return _format_prequantized_decimal(working, min_frac, spec)


def _parse_to_decimal(string: object, locale_tag: str, *, method: str) -> Decimal:
    if not isinstance(string, str):
        raise TypeError(
            f"Number.{method}() expects a str, got {type(string).__name__}."
        )
    if len(string) > _MAX_PARSE_LENGTH:
        raise ValueError(
            f"Numeric string exceeds maximum supported length of {_MAX_PARSE_LENGTH} in Number.{method}()."
        )
    s = string.strip()
    if not s:
        raise ValueError(f"Cannot parse empty string in Number.{method}().")

    s = s.replace("\u2212", "-")
    sign = ""
    body = s
    if s[0] in ("+", "-"):
        sign = "-" if s[0] == "-" else ""
        body = s[1:]
    if not body:
        raise ValueError(f"Invalid numeric string {string!r} in Number.{method}().")

    spec = _resolve_locale_spec(locale_tag)
    if spec.group_sep == " ":
        body = body.replace("\u00a0", " ").replace("\u202f", " ")
    elif spec.group_sep == "'":
        body = body.replace("\u2019", "'")

    parts = body.split(spec.decimal_sep)
    if len(parts) > 2:
        raise ValueError(
            f"Invalid numeric string {string!r} for locale {locale_tag!r} in Number.{method}()."
        )

    int_part = parts[0]
    frac_part = ""
    if len(parts) == 2:
        frac_part = parts[1]
        if not frac_part or not (frac_part.isascii() and frac_part.isdigit()):
            raise ValueError(
                f"Invalid fractional digits in {string!r} for locale {locale_tag!r} in Number.{method}()."
            )

    if int_part == "":
        if len(parts) != 2:
            raise ValueError(f"Invalid numeric string {string!r} in Number.{method}().")
        clean_int = "0"
    elif spec.group_sep and spec.group_sep in int_part:
        groups = int_part.split(spec.group_sep)
        if any(not (g and g.isascii() and g.isdigit()) for g in groups):
            raise ValueError(
                f"Malformed digit grouping in {string!r} for locale {locale_tag!r} in Number.{method}()."
            )
        if not (1 <= len(groups[0]) <= spec.secondary_group):
            raise ValueError(
                f"Malformed leading digit group in {string!r} for locale {locale_tag!r} in Number.{method}()."
            )
        if len(groups[-1]) != spec.primary_group:
            raise ValueError(
                f"Malformed trailing digit group in {string!r} for locale {locale_tag!r} in Number.{method}()."
            )
        if any(len(g) != spec.secondary_group for g in groups[1:-1]):
            raise ValueError(
                f"Malformed interior digit group in {string!r} for locale {locale_tag!r} in Number.{method}()."
            )
        clean_int = "".join(groups)
    else:
        if not (int_part.isascii() and int_part.isdigit()):
            raise ValueError(
                f"Invalid numeric string {string!r} for locale {locale_tag!r} in Number.{method}()."
            )
        clean_int = int_part

    dec_str = f"{sign}{clean_int}" + (f".{frac_part}" if frac_part else "")
    parsed = Decimal(dec_str)
    if parsed.is_zero():
        return Decimal(0)
    if abs(parsed.adjusted()) > _MAX_EXPONENT:
        raise ValueError(
            f"Parsed numeric magnitude exceeds supported bounds in Number.{method}()."
        )
    return parsed


def _spell_below_1000(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        tens_word = _TENS[n // 10]
        rem = n % 10
        return f"{tens_word}-{_ONES[rem]}" if rem else tens_word
    hundreds_word = f"{_ONES[n // 100]} hundred"
    rem = n % 100
    if rem == 0:
        return hundreds_word
    return f"{hundreds_word} and {_spell_below_1000(rem)}"


def _spell_english(d: Decimal) -> str:
    clean = _strip_decimal_trailing_zeros(d)
    if clean.is_zero():
        return "zero"

    is_negative = clean.is_signed() and not clean.is_zero()
    abs_d = clean.copy_abs()
    int_val = int(abs_d)
    if int_val >= 10**36:
        raise ValueError("Number is too large to spell.")

    _, _, frac_digits = _split_decimal_parts(abs_d)

    if int_val == 0:
        int_words = "zero"
    else:
        chunks: list[tuple[int, int, str]] = []
        remaining = int_val
        scale_idx = 0
        while remaining > 0:
            remaining, chunk = divmod(remaining, 1000)
            if chunk > 0:
                chunk_words = _spell_below_1000(chunk)
                scale_name = _SCALE_NAMES[scale_idx]
                phrase = f"{chunk_words} {scale_name}" if scale_name else chunk_words
                chunks.append((scale_idx, chunk, phrase))
            scale_idx += 1
        chunks.reverse()
        if len(chunks) > 1 and chunks[-1][0] == 0 and chunks[-1][1] < 100:
            head = " ".join(part[2] for part in chunks[:-1])
            int_words = f"{head} and {chunks[-1][2]}"
        else:
            int_words = " ".join(part[2] for part in chunks)

    if frac_digits:
        frac_words = " point " + " ".join(_DIGIT_WORDS[ch] for ch in frac_digits)
    else:
        frac_words = ""

    prefix = "minus " if is_negative else ""
    return f"{prefix}{int_words}{frac_words}"


class Number:
    """
    Stateless-style utility facade for locale-aware number formatting, currency
    rendering, human scaling, file sizes, localized parsing, ordinals,
    English spelling, and decimal trimming.

    Note:
        ``use_locale()`` and ``use_currency()`` configure process-wide defaults
        intended for application startup (e.g. ``ServiceProvider.boot()``). For
        per-request overrides inside concurrent ASGI handlers or middleware, use
        ``with Number.with_locale(...):`` and ``with Number.with_currency(...):``
        which isolate overrides cleanly via ``contextvars.ContextVar``.
    """

    @classmethod
    def default_locale(cls) -> str:
        """Return the active default locale tag (task-scoped override or global default)."""
        scoped = _scoped_locale.get()
        return scoped if scoped is not None else _global_locale

    @classmethod
    def use_locale(cls, locale: str) -> None:
        """Set the global bootstrap default locale tag for subsequent ``Number`` calls."""
        global _global_locale
        _global_locale = _normalize_locale_tag(locale, method="use_locale")

    @classmethod
    def default_currency(cls) -> str:
        """Return the active default ISO-4217 currency code."""
        scoped = _scoped_currency.get()
        return scoped if scoped is not None else _global_currency

    @classmethod
    def use_currency(cls, currency: str) -> None:
        """Set the global bootstrap default ISO-4217 currency code."""
        global _global_currency
        _global_currency = _normalize_currency_code(currency, method="use_currency")

    @classmethod
    @contextmanager
    def with_locale(cls, locale: str) -> Generator[None]:
        """Temporarily override ``default_locale()`` within the current async task/context."""
        normalized = _normalize_locale_tag(locale, method="with_locale")
        token = _scoped_locale.set(normalized)
        try:
            yield
        finally:
            _scoped_locale.reset(token)

    @classmethod
    @contextmanager
    def with_currency(cls, currency: str) -> Generator[None]:
        """Temporarily override ``default_currency()`` within the current async task/context."""
        normalized = _normalize_currency_code(currency, method="with_currency")
        token = _scoped_currency.set(normalized)
        try:
            yield
        finally:
            _scoped_currency.reset(token)

    @classmethod
    def format(
        cls,
        number: Numeric,
        precision: int | None = None,
        max_precision: int | None = None,
        locale: str | None = None,
    ) -> str:
        """Format a numeric value as a locale-aware decimal string."""
        d = _to_decimal(number, method="format")
        prec = _validate_precision(precision, name="precision", method="format")
        max_prec = _validate_precision(
            max_precision, name="max_precision", method="format"
        )
        effective_locale = (
            cls.default_locale()
            if locale is None
            else _normalize_locale_tag(locale, method="format")
        )
        spec = _resolve_locale_spec(effective_locale)
        return _format_decimal_with_spec(d, prec, max_prec, spec)

    @classmethod
    def currency(
        cls,
        number: Numeric,
        in_: str | None = None,
        locale: str | None = None,
        precision: int | None = None,
    ) -> str:
        """Format a numeric value as a localized ISO-4217 currency string."""
        d = _to_decimal(number, method="currency")
        currency_code = (
            cls.default_currency()
            if in_ is None
            else _normalize_currency_code(in_, method="currency")
        )
        effective_locale = (
            cls.default_locale()
            if locale is None
            else _normalize_locale_tag(locale, method="currency")
        )
        currency_spec = _resolve_currency_spec(currency_code)
        locale_spec = _resolve_locale_spec(effective_locale)
        effective_precision = (
            currency_spec.minor_units
            if precision is None
            else _validate_required_precision(
                precision, name="precision", method="currency"
            )
        )

        quantized = _quantize_decimal(d, effective_precision)
        is_negative = quantized.is_signed() and not quantized.is_zero()
        formatted_abs = _format_prequantized_decimal(
            quantized.copy_abs(), effective_precision, locale_spec
        )
        sign = "-" if is_negative else ""

        if locale_spec.currency_position == "suffix":
            return f"{sign}{formatted_abs} {currency_spec.symbol}"

        space = (
            " " if (locale_spec.currency_space or currency_spec.requires_space) else ""
        )
        return f"{sign}{currency_spec.symbol}{space}{formatted_abs}"

    @classmethod
    def for_humans(
        cls,
        number: Numeric,
        precision: int = 0,
        max_precision: int | None = None,
        abbreviate: bool = False,
        *,
        locale: str | None = None,
    ) -> str:
        """Format a numeric value using human-readable scale words or short abbreviations."""
        if not isinstance(abbreviate, bool):
            raise TypeError(
                f"Number.for_humans() expects abbreviate to be a bool, got {type(abbreviate).__name__}."
            )
        d = _to_decimal(number, method="for_humans")
        prec = _validate_required_precision(
            precision, name="precision", method="for_humans"
        )
        max_prec = _validate_precision(
            max_precision, name="max_precision", method="for_humans"
        )
        if max_prec is not None and max_prec < prec:
            raise ValueError("max_precision cannot be less than precision.")
        effective_locale = (
            cls.default_locale()
            if locale is None
            else _normalize_locale_tag(locale, method="for_humans")
        )
        target_precision = max_prec if max_prec is not None else prec
        spec = _resolve_locale_spec(effective_locale)

        abs_d = d.copy_abs()
        tier_idx = 0
        for idx, threshold in enumerate(_HUMAN_TIER_THRESHOLDS):
            if abs_d >= threshold:
                tier_idx = idx

        tier_exp = _HUMAN_TIERS[tier_idx][0]
        digit_count = len(d.as_tuple().digits)
        adjusted_abs = abs(d.adjusted()) if not d.is_zero() else 0
        quantum = _QUANTUMS[target_precision]
        with localcontext(DefaultContext) as ctx:
            ctx.prec = max(64, digit_count + target_precision + adjusted_abs + 24)
            ctx.rounding = ROUND_HALF_UP
            scaled = d.scaleb(-tier_exp)
            rounded = scaled.quantize(quantum)
            if rounded.copy_abs() >= Decimal(1000) and tier_idx < len(_HUMAN_TIERS) - 1:
                tier_idx += 1
                tier_exp = _HUMAN_TIERS[tier_idx][0]
                scaled = d.scaleb(-tier_exp)
                rounded = scaled.quantize(quantum)

        if rounded.is_zero():
            rounded = (
                Decimal((0, (0,), -target_precision))
                if target_precision > 0
                else Decimal(0)
            )
        working = (
            rounded if max_prec is None else _strip_decimal_trailing_zeros(rounded)
        )
        formatted = _format_prequantized_decimal(working, prec, spec)
        suffix = _HUMAN_TIERS[tier_idx][1] if abbreviate else _HUMAN_TIERS[tier_idx][2]
        return f"{formatted}{suffix}"

    @classmethod
    def abbreviate(
        cls,
        number: Numeric,
        precision: int = 0,
        max_precision: int | None = None,
        *,
        locale: str | None = None,
    ) -> str:
        """Format a numeric value with short unit suffixes (``1K``, ``1.23M``)."""
        return cls.for_humans(
            number,
            precision=precision,
            max_precision=max_precision,
            abbreviate=True,
            locale=locale,
        )

    @classmethod
    def file_size(
        cls,
        size: Numeric,
        precision: int = 0,
        max_precision: int | None = None,
    ) -> str:
        """Format a byte count using 1024-based binary size units (``B``..``YB``)."""
        d = _to_decimal(size, method="file_size")
        prec = _validate_required_precision(
            precision, name="precision", method="file_size"
        )
        max_prec = _validate_precision(
            max_precision, name="max_precision", method="file_size"
        )
        if max_prec is not None and max_prec < prec:
            raise ValueError("max_precision cannot be less than precision.")
        target_precision = max_prec if max_prec is not None else prec

        abs_d = d.copy_abs()
        unit_idx = 0
        for idx, divisor in enumerate(_FILE_SIZE_DIVISORS):
            if abs_d >= divisor:
                unit_idx = idx

        digit_count = len(d.as_tuple().digits)
        adjusted_abs = abs(d.adjusted()) if not d.is_zero() else 0
        quantum = _QUANTUMS[target_precision]
        with localcontext(DefaultContext) as ctx:
            ctx.prec = max(128, digit_count + target_precision + adjusted_abs + 96)
            ctx.rounding = ROUND_HALF_UP
            scaled = d / _FILE_SIZE_DIVISORS[unit_idx]
            rounded = scaled.quantize(quantum)
            if (
                rounded.copy_abs() >= Decimal(1024)
                and unit_idx < len(_FILE_SIZE_UNITS) - 1
            ):
                unit_idx += 1
                scaled = d / _FILE_SIZE_DIVISORS[unit_idx]
                rounded = scaled.quantize(quantum)

        if rounded.is_zero():
            rounded = (
                Decimal((0, (0,), -target_precision))
                if target_precision > 0
                else Decimal(0)
            )
        working = (
            rounded if max_prec is None else _strip_decimal_trailing_zeros(rounded)
        )
        formatted = _format_prequantized_decimal(working, prec, _TECHNICAL_SPEC)
        return f"{formatted} {_FILE_SIZE_UNITS[unit_idx]}"

    @overload
    @classmethod
    def trim(cls, number: int) -> int: ...

    @overload
    @classmethod
    def trim(cls, number: float) -> int | float: ...

    @overload
    @classmethod
    def trim(cls, number: Decimal) -> Decimal: ...

    @overload
    @classmethod
    def trim(cls, number: Numeric) -> Numeric: ...

    @classmethod
    def trim(cls, number: Numeric) -> Numeric:
        """Strip trailing fractional zeros while preserving numeric type precision."""
        if isinstance(number, bool):
            raise TypeError(
                "Number.trim() does not accept bool; expected int, float, or Decimal."
            )
        if isinstance(number, Decimal):
            d = _to_decimal(number, method="trim")
            return _strip_decimal_trailing_zeros(d)
        if isinstance(number, int):
            _to_decimal(number, method="trim")
            return number
        if isinstance(number, float):
            if not math.isfinite(number):
                raise ValueError(
                    f"Number.trim() requires a finite number, got {number!r}."
                )
            if number == 0.0:
                return 0
            if number.is_integer():
                return int(number)
            return number
        raise TypeError(
            f"Number.trim() expects int, float, or Decimal, got {type(number).__name__}."
        )

    @classmethod
    def parse(cls, string: str, locale: str | None = None) -> float:
        """Parse a localized numeric string into a ``float``."""
        effective_locale = (
            cls.default_locale()
            if locale is None
            else _normalize_locale_tag(locale, method="parse")
        )
        parsed = _parse_to_decimal(string, effective_locale, method="parse")
        val = float(parsed)
        if not math.isfinite(val):
            raise ValueError(f"Parsed value overflows float range: {string!r}.")
        return 0.0 if val == 0.0 else val

    @classmethod
    def parse_int(cls, string: str, locale: str | None = None) -> int:
        """Parse a localized numeric string into an ``int`` truncated toward zero."""
        effective_locale = (
            cls.default_locale()
            if locale is None
            else _normalize_locale_tag(locale, method="parse_int")
        )
        parsed = _parse_to_decimal(string, effective_locale, method="parse_int")
        return int(parsed)

    @classmethod
    def ordinal(cls, number: Numeric, locale: str | None = None) -> str:
        """Return the localized ordinal representation of a whole integer."""
        d = _to_decimal(number, method="ordinal")
        cleaned = _strip_decimal_trailing_zeros(d)
        if int(cleaned.as_tuple().exponent) < 0:
            raise ValueError("Number.ordinal() requires a whole integer value.")
        n = int(cleaned)
        effective_locale = (
            cls.default_locale()
            if locale is None
            else _normalize_locale_tag(locale, method="ordinal")
        )
        spec = _resolve_locale_spec(effective_locale)
        sign_str = "-" if n < 0 else ""
        grouped_abs = _format_grouped_digits(str(abs(n)), spec)
        formatted = f"{sign_str}{grouped_abs}"

        style = spec.ordinal_style
        if style == "de":
            return f"{formatted}."
        if style == "fr":
            suffix = "er" if abs(n) == 1 else "e"
            return f"{formatted}{suffix}"
        if style in ("es", "it", "pt"):
            return f"{formatted}º"
        if style == "nl":
            return f"{formatted}e"
        if style == "sv":
            abs_n = abs(n)
            suffix = (
                ":a" if abs_n % 10 in (1, 2) and abs_n % 100 not in (11, 12) else ":e"
            )
            return f"{formatted}{suffix}"
        if style == "cjk":
            return f"{sign_str}第{grouped_abs}"

        abs_n = abs(n)
        if abs_n % 100 in (11, 12, 13):
            suffix = "th"
        else:
            suffix = {1: "st", 2: "nd", 3: "rd"}.get(abs_n % 10, "th")
        return f"{formatted}{suffix}"

    @classmethod
    def spell(
        cls,
        number: Numeric,
        locale: str | None = None,
        after: Numeric | None = None,
        until: Numeric | None = None,
    ) -> str:
        """Spell out a number in English words, with optional numeric thresholds."""
        d = _to_decimal(number, method="spell")
        after_d = _to_decimal(after, method="spell") if after is not None else None
        until_d = _to_decimal(until, method="spell") if until is not None else None
        effective_locale = (
            cls.default_locale()
            if locale is None
            else _normalize_locale_tag(locale, method="spell")
        )
        base_lang = effective_locale.replace("-", "_").split("_", 1)[0].lower()
        if base_lang != "en":
            raise ValueError(
                f"Number.spell() currently supports English ('en') locales only, got {effective_locale!r}."
            )

        spec = _resolve_locale_spec(effective_locale)
        if after_d is not None and d <= after_d:
            return _format_decimal_with_spec(d, None, None, spec)
        if until_d is not None and d >= until_d:
            return _format_decimal_with_spec(d, None, None, spec)

        return _spell_english(d)


__all__ = ["Number", "Numeric"]
