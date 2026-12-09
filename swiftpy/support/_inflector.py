"""
Internal English inflection and identifier case rules shared by ORM and string helpers.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Final

_UNCOUNTABLES: Final[frozenset[str]] = frozenset(
    {
        "advice",
        "aircraft",
        "audio",
        "baggage",
        "bison",
        "buffalo",
        "cattle",
        "chassis",
        "cod",
        "compensation",
        "coreopsis",
        "data",
        "deer",
        "elk",
        "equipment",
        "evidence",
        "feedback",
        "fish",
        "flounder",
        "furniture",
        "gold",
        "hardware",
        "heather",
        "information",
        "knowledge",
        "luggage",
        "mackerel",
        "mail",
        "media",
        "money",
        "moose",
        "music",
        "news",
        "offspring",
        "plankton",
        "police",
        "pork",
        "progress",
        "rain",
        "research",
        "rice",
        "salmon",
        "scissors",
        "series",
        "shambles",
        "sheep",
        "silver",
        "software",
        "species",
        "swine",
        "traffic",
        "trout",
        "tuna",
        "weather",
        "wheat",
        "whereabouts",
    }
)

_IRREGULARS: Final[dict[str, str]] = {
    "alumna": "alumnae",
    "alumnus": "alumni",
    "analysis": "analyses",
    "axis": "axes",
    "basis": "bases",
    "calf": "calves",
    "child": "children",
    "crisis": "crises",
    "criterion": "criteria",
    "curriculum": "curricula",
    "datum": "data",
    "diagnosis": "diagnoses",
    "echo": "echoes",
    "elf": "elves",
    "fireman": "firemen",
    "foot": "feet",
    "goose": "geese",
    "half": "halves",
    "hero": "heroes",
    "human": "humans",
    "knife": "knives",
    "leaf": "leaves",
    "life": "lives",
    "loaf": "loaves",
    "louse": "lice",
    "man": "men",
    "medium": "media",
    "memorandum": "memoranda",
    "mouse": "mice",
    "oasis": "oases",
    "ox": "oxen",
    "parenthesis": "parentheses",
    "person": "people",
    "phenomenon": "phenomena",
    "policeman": "policemen",
    "potato": "potatoes",
    "quiz": "quizzes",
    "radius": "radii",
    "salesman": "salesmen",
    "self": "selves",
    "shelf": "shelves",
    "spokesman": "spokesmen",
    "synopsis": "synopses",
    "thesis": "theses",
    "thief": "thieves",
    "tomato": "tomatoes",
    "tooth": "teeth",
    "wife": "wives",
    "wolf": "wolves",
    "woman": "women",
}

_REVERSE_IRREGULARS: Final[dict[str, str]] = {
    **{plural: singular for singular, plural in _IRREGULARS.items()},
    "cacti": "cactus",
    "foci": "focus",
    "fungi": "fungus",
    "indices": "index",
    "matrices": "matrix",
    "nuclei": "nucleus",
    "octopi": "octopus",
    "vertices": "vertex",
}

_PLURAL_RULES: Final[list[tuple[re.Pattern[str], str]]] = [
    (re.compile(r"(quiz)$", re.IGNORECASE), r"\1zes"),
    (re.compile(r"^(ox)$", re.IGNORECASE), r"\1en"),
    (re.compile(r"([ml])ouse$", re.IGNORECASE), r"\1ice"),
    (re.compile(r"(matr|vert|ind)(?:ix|ex)$", re.IGNORECASE), r"\1ices"),
    (re.compile(r"(ax|test)is$", re.IGNORECASE), r"\1es"),
    (re.compile(r"sis$", re.IGNORECASE), "ses"),
    (re.compile(r"(x|ch|ss|sh)$", re.IGNORECASE), r"\1es"),
    (re.compile(r"([^aeiouy]|qu)y$", re.IGNORECASE), r"\1ies"),
    (re.compile(r"(?:([^f])fe|([lr])f)$", re.IGNORECASE), r"\1\2ves"),
    (re.compile(r"([ti])um$", re.IGNORECASE), r"\1a"),
    (re.compile(r"(buffal|tomat)o$", re.IGNORECASE), r"\1oes"),
    (re.compile(r"(bu)s$", re.IGNORECASE), r"\1ses"),
    (re.compile(r"(alias|status|campus|virus)$", re.IGNORECASE), r"\1es"),
    (re.compile(r"(octop)us$", re.IGNORECASE), r"\1uses"),
    (re.compile(r"s$", re.IGNORECASE), "s"),
    (re.compile(r"$"), "s"),
]

_SINGULAR_RULES: Final[list[tuple[re.Pattern[str], str]]] = [
    (re.compile(r"(quiz)zes$", re.IGNORECASE), r"\1"),
    (re.compile(r"(database)s$", re.IGNORECASE), r"\1"),
    (re.compile(r"(matr)ices$", re.IGNORECASE), r"\1ix"),
    (re.compile(r"(vert|ind)ices$", re.IGNORECASE), r"\1ex"),
    (re.compile(r"^(ox)en$", re.IGNORECASE), r"\1"),
    (re.compile(r"(alias|status|campus|virus)es$", re.IGNORECASE), r"\1"),
    (re.compile(r"(octop|vir)i$", re.IGNORECASE), r"\1us"),
    (re.compile(r"(cris|ax|test)es$", re.IGNORECASE), r"\1is"),
    (re.compile(r"(shoe)s$", re.IGNORECASE), r"\1"),
    (re.compile(r"(o)es$", re.IGNORECASE), r"\1"),
    (re.compile(r"(bus)es$", re.IGNORECASE), r"\1"),
    (re.compile(r"([ml])ice$", re.IGNORECASE), r"\1ouse"),
    (re.compile(r"(x|ch|ss|sh)es$", re.IGNORECASE), r"\1"),
    (re.compile(r"(m)ovies$", re.IGNORECASE), r"\1ovie"),
    (re.compile(r"(s)eries$", re.IGNORECASE), r"\1eries"),
    (re.compile(r"([^aeiouy]|qu)ies$", re.IGNORECASE), r"\1y"),
    (re.compile(r"([lr])ves$", re.IGNORECASE), r"\1f"),
    (re.compile(r"(tive)s$", re.IGNORECASE), r"\1"),
    (re.compile(r"(hive)s$", re.IGNORECASE), r"\1"),
    (re.compile(r"([^f])ves$", re.IGNORECASE), r"\1fe"),
    (re.compile(r"(^analy)ses$", re.IGNORECASE), r"\1sis"),
    (
        re.compile(
            r"((a)naly|(b)a|(d)iagno|(p)arenthe|(p)rogno|(s)ynop|(t)he)ses$",
            re.IGNORECASE,
        ),
        r"\1\2sis",
    ),
    (re.compile(r"([ti])a$", re.IGNORECASE), r"\1um"),
    (re.compile(r"(n)ews$", re.IGNORECASE), r"\1ews"),
    (re.compile(r"(ss)$", re.IGNORECASE), r"\1"),
    (re.compile(r"s$", re.IGNORECASE), ""),
]

_TRAILING_STUDLY_WORD_RE: Final[re.Pattern[str]] = re.compile(
    r"^(.*?)([A-Z][a-z0-9]*)$"
)


def _match_case(source: str, target: str) -> str:
    if not source or not target:
        return target
    if source.isupper():
        return target.upper()
    if source[0].isupper():
        return target[0].upper() + target[1:]
    return target


def _snake_repl(delimiter: str) -> Callable[[re.Match[str]], str]:
    def _repl(match: re.Match[str]) -> str:
        return f"{match.group(1)}{delimiter}{match.group(2)}"

    return _repl


def snake_case(name: str, delimiter: str = "_") -> str:
    """
    Convert PascalCase, camelCase, whitespace-delimited, or acronym identifiers to snake_case.
    """
    if not isinstance(name, str):
        raise TypeError(f"snake_case() expects a str, got {type(name).__name__}.")
    if not isinstance(delimiter, str):
        raise TypeError(
            f"snake_case() delimiter must be a str, got {type(delimiter).__name__}."
        )
    if not name:
        return name

    # Preserve existing underscores when using default delimiter and already clean lowercase
    if delimiter == "_" and "_" in name and name.islower() and " " not in name:
        return name

    normalized = name
    if any(ch.isspace() for ch in normalized):
        normalized = re.sub(r"\s+", _snake_literal_single(delimiter), normalized.strip())

    # 1. Separate consecutive uppercase runs followed by titlecase/lowercase (APIKey -> API_Key)
    repl_fn = _snake_repl(delimiter)
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", repl_fn, normalized)
    # 2. Separate lowercase/digit followed by uppercase (oauth2Client -> oauth2_Client)
    s2 = re.sub(r"([a-z0-9])([A-Z])", repl_fn, s1)
    if delimiter:
        s2 = re.sub(rf"(?:{re.escape(delimiter)}){{2,}}", _snake_literal_single(delimiter), s2)
    return s2.lower()


def _snake_literal_single(delimiter: str) -> Callable[[re.Match[str]], str]:
    def _repl(_match: re.Match[str]) -> str:
        return delimiter

    return _repl


def _transform_last_word(word: str, *, to_plural: bool) -> str:
    if not word:
        return word

    lower = word.lower()
    if lower in _UNCOUNTABLES:
        return word

    irregular_table = _IRREGULARS if to_plural else _REVERSE_IRREGULARS
    if lower in irregular_table:
        return _match_case(word, irregular_table[lower])

    if not to_plural and lower in _IRREGULARS:
        # Word is already singular (e.g. singularize("child") -> "child")
        return word
    if to_plural and lower in _REVERSE_IRREGULARS and lower not in _IRREGULARS:
        # Word is already plural (e.g. pluralize("children") -> "children")
        return word

    rules = _PLURAL_RULES if to_plural else _SINGULAR_RULES
    for pattern, replacement in rules:
        if pattern.search(word):
            transformed = pattern.sub(replacement, word)
            return _match_case(word, transformed)

    return _match_case(word, word + "s" if to_plural else word)


def pluralize(word: str) -> str:
    """Pluralize an English word or snake_cased identifier, preserving capitalization."""
    if not isinstance(word, str):
        raise TypeError(f"pluralize() expects a str, got {type(word).__name__}.")
    if not word:
        return word

    parts = word.split("_")
    parts[-1] = _transform_last_word(parts[-1], to_plural=True)
    return "_".join(parts)


def singularize(word: str) -> str:
    """Singularize an English word or snake_cased identifier, preserving capitalization."""
    if not isinstance(word, str):
        raise TypeError(f"singularize() expects a str, got {type(word).__name__}.")
    if not word:
        return word

    parts = word.split("_")
    parts[-1] = _transform_last_word(parts[-1], to_plural=False)
    return "_".join(parts)


def plural_studly(value: str, *, to_plural: bool = True) -> str:
    """Pluralize or singularize the trailing StudlyCase word of ``value``."""
    if not isinstance(value, str):
        raise TypeError(f"plural_studly() expects a str, got {type(value).__name__}.")
    if not value:
        return value

    match = _TRAILING_STUDLY_WORD_RE.match(value)
    if match is None:
        return pluralize(value) if to_plural else singularize(value)

    prefix, tail = match.group(1), match.group(2)
    transformed = (
        _transform_last_word(tail, to_plural=True)
        if to_plural
        else _transform_last_word(tail, to_plural=False)
    )
    return f"{prefix}{transformed}"


__all__ = [
    "plural_studly",
    "pluralize",
    "singularize",
    "snake_case",
]
