"""
Zero-dependency pure-Python Unicode transliteration and ASCII folding tables.
"""

from __future__ import annotations

import unicodedata
from typing import Final

# Language-specific transliterations applied before general Unicode decomposition.
_LANGUAGE_MAPS: Final[dict[str, dict[str, str]]] = {
    "de": {
        "Ä": "Ae",
        "Ö": "Oe",
        "Ü": "Ue",
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
        "ẞ": "SS",
    },
    "da": {"Æ": "Ae", "æ": "ae", "Ø": "Oe", "ø": "oe", "Å": "Aa", "å": "aa"},
    "sv": {"Ä": "Ae", "ä": "ae", "Ö": "Oe", "ö": "oe", "Å": "Aa", "å": "aa"},
    "tr": {
        "Ç": "C",
        "ç": "c",
        "Ğ": "G",
        "ğ": "g",
        "İ": "I",
        "ı": "i",
        "Ö": "O",
        "ö": "o",
        "Ş": "S",
        "ş": "s",
        "Ü": "U",
        "ü": "u",
    },
    "pl": {
        "Ą": "A",
        "ą": "a",
        "Ć": "C",
        "ć": "c",
        "Ę": "E",
        "ę": "e",
        "Ł": "L",
        "ł": "l",
        "Ń": "N",
        "ń": "n",
        "Ó": "O",
        "ó": "o",
        "Ś": "S",
        "ś": "s",
        "Ź": "Z",
        "ź": "z",
        "Ż": "Z",
        "ż": "z",
    },
}

# Non-NFKD-decomposable Latin ligatures, European strokes, typography, Greek, and Cyrillic.
_CHAR_MAP: Final[dict[str, str]] = {
    "ß": "ss",
    "ẞ": "SS",
    "Æ": "AE",
    "æ": "ae",
    "Œ": "OE",
    "œ": "oe",
    "Ø": "O",
    "ø": "o",
    "Ł": "L",
    "ł": "l",
    "Đ": "D",
    "đ": "d",
    "Ð": "D",
    "ð": "d",
    "Þ": "TH",
    "þ": "th",
    "Ħ": "H",
    "ħ": "h",
    "Ĳ": "IJ",
    "ĳ": "ij",
    "Ŋ": "NG",
    "ŋ": "ng",
    "Ŧ": "T",
    "ŧ": "t",
    "ı": "i",
    "İ": "I",
    "ĸ": "k",
    "ŉ": "n",
    "ſ": "s",
    "Ə": "E",
    "ə": "e",
    # Typographic punctuation & symbols
    "‘": "'",
    "’": "'",
    "‚": ",",
    "‛": "'",
    "“": '"',
    "”": '"',
    "„": '"',
    "‟": '"',
    "«": '"',
    "»": '"',
    "‹": "'",
    "›": "'",
    "–": "-",
    "—": "-",
    "―": "-",
    "‐": "-",
    "‑": "-",
    "‒": "-",
    "−": "-",
    "…": "...",
    "•": "*",
    "·": ".",
    "×": "x",
    "÷": "/",
    "©": "(c)",
    "®": "(r)",
    "™": "(tm)",
    "№": "No",
    # Cyrillic
    "А": "A",
    "Б": "B",
    "В": "V",
    "Г": "G",
    "Д": "D",
    "Е": "E",
    "Ё": "Yo",
    "Ж": "Zh",
    "З": "Z",
    "И": "I",
    "Й": "Y",
    "К": "K",
    "Л": "L",
    "М": "M",
    "Н": "N",
    "О": "O",
    "П": "P",
    "Р": "R",
    "С": "S",
    "Т": "T",
    "У": "U",
    "Ф": "F",
    "Х": "Kh",
    "Ц": "Ts",
    "Ч": "Ch",
    "Ш": "Sh",
    "Щ": "Shch",
    "Ъ": "",
    "Ы": "Y",
    "Ь": "",
    "Э": "E",
    "Ю": "Yu",
    "Я": "Ya",
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "yo",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
    "І": "I",
    "і": "i",
    "Ї": "Yi",
    "ї": "yi",
    "Є": "Ye",
    "є": "ye",
    "Ґ": "G",
    "ґ": "g",
    # Greek
    "Α": "A",
    "Β": "B",
    "Γ": "G",
    "Δ": "D",
    "Ε": "E",
    "Ζ": "Z",
    "Η": "I",
    "Θ": "Th",
    "Ι": "I",
    "Κ": "K",
    "Λ": "L",
    "Μ": "M",
    "Ν": "N",
    "Ξ": "Ks",
    "Ο": "O",
    "Π": "P",
    "Ρ": "R",
    "Σ": "S",
    "Τ": "T",
    "Υ": "Y",
    "Φ": "F",
    "Χ": "Ch",
    "Ψ": "Ps",
    "Ω": "O",
    "α": "a",
    "β": "b",
    "γ": "g",
    "δ": "d",
    "ε": "e",
    "ζ": "z",
    "η": "i",
    "θ": "th",
    "ι": "i",
    "κ": "k",
    "λ": "l",
    "μ": "m",
    "ν": "n",
    "ξ": "ks",
    "ο": "o",
    "π": "p",
    "ρ": "r",
    "σ": "s",
    "ς": "s",
    "τ": "t",
    "υ": "y",
    "φ": "f",
    "χ": "ch",
    "ψ": "ps",
    "ω": "o",
}

_LANGUAGE_TRANSLATION_TABLES: Final[dict[str, dict[int, str]]] = {
    lang: str.maketrans(mapping) for lang, mapping in _LANGUAGE_MAPS.items()
}
_CHAR_TRANSLATION_TABLE: Final[dict[int, str]] = str.maketrans(_CHAR_MAP)


def _normalize_language_code(language: str) -> str:
    cleaned = language.strip().lower().replace("-", "_")
    if "_" in cleaned:
        return cleaned.split("_", 1)[0]
    return cleaned


def _transliterate_chars(
    value: str,
    *,
    language: str,
    unknown: str | None,
    strict: bool,
) -> str:
    text = value
    lang_key = _normalize_language_code(language)
    lang_table = _LANGUAGE_TRANSLATION_TABLES.get(lang_key)
    if lang_table is not None:
        text = text.translate(lang_table)

    text = text.translate(_CHAR_TRANSLATION_TABLE)
    normalized = unicodedata.normalize("NFKD", text)

    out: list[str] = []
    for ch in normalized:
        if unicodedata.category(ch) == "Mn":
            continue
        code = ord(ch)
        if code < 128:
            if strict and code < 32 and ch not in ("\t", "\n", "\r"):
                if unknown is not None:
                    out.append(unknown)
                continue
            if strict and code == 127:
                if unknown is not None:
                    out.append(unknown)
                continue
            out.append(ch)
        elif unknown is not None:
            out.append(unknown)
    return "".join(out)


def to_ascii(value: str, language: str = "en") -> str:
    """Transliterate ``value`` to 7-bit ASCII, dropping unmappable characters."""
    if not isinstance(value, str):
        raise TypeError(f"ascii() expects a str, got {type(value).__name__}.")
    if not isinstance(language, str):
        raise TypeError(
            f"ascii() language must be a str, got {type(language).__name__}."
        )
    if not value:
        return value
    return _transliterate_chars(value, language=language, unknown=None, strict=False)


def transliterate(value: str, unknown: str = "?", strict: bool = False) -> str:
    """Transliterate ``value`` to its closest ASCII representation."""
    if not isinstance(value, str):
        raise TypeError(f"transliterate() expects a str, got {type(value).__name__}.")
    if not isinstance(unknown, str):
        raise TypeError(
            f"transliterate() unknown must be a str, got {type(unknown).__name__}."
        )
    if not isinstance(strict, bool):
        raise TypeError(
            f"transliterate() strict must be a bool, got {type(strict).__name__}."
        )
    if not value:
        return value
    return _transliterate_chars(
        value,
        language="en",
        unknown=unknown,
        strict=strict,
    )


__all__ = [
    "to_ascii",
    "transliterate",
]
