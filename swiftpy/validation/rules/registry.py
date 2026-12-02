from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

from swiftpy.core.config import ConfigurationError
from swiftpy.filesystem.uploads.uploaded_file import UploadedFile
from swiftpy.filesystem.uploads.validators import is_size_with_unit, parse_size_to_bytes
from swiftpy.validation.protocols import ValidatorRule
from swiftpy.validation.rules.builtin import (
    BailRule,
    BetweenRule,
    BoolRule,
    EmailRule,
    FloatRule,
    InRule,
    IntRule,
    MaxRule,
    MinRule,
    NotInRule,
    RegexRule,
    StrRule,
    UrlRule,
)
from swiftpy.validation.rules.exists import ExistsRule
from swiftpy.validation.rules.file import (
    ExtensionsRule,
    FileRule,
    ImageRule,
    MimesRule,
    MimeTypesRule,
)
from swiftpy.validation.rules.required import NullableRule, RequiredRule, SometimesRule
from swiftpy.validation.rules.unique import UniqueRule


def _split_unescaped(text: str, delimiter: str) -> list[str]:
    """Split text by delimiter, ignoring escaped delimiters (e.g. \\| or \\:) while preserving backslash pairs."""
    tokens: list[str] = []
    current: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        char = text[i]
        if char == "\\":
            if i + 1 < n and text[i + 1] == delimiter:
                current.append(delimiter)
                i += 2
                continue
            if i + 1 < n and text[i + 1] == "\\":
                current.append("\\\\")
                i += 2
                continue
            current.append("\\")
            i += 1
            continue
        if char == delimiter:
            tokens.append("".join(current))
            current = []
            i += 1
            continue
        current.append(char)
        i += 1
    tokens.append("".join(current))
    return tokens


def _parse_num(val: str) -> int | float:
    """Parse string into finite int or float, raising ConfigurationError on invalid input."""
    clean = val.strip()
    if not clean:
        raise ConfigurationError("Numeric validation rule argument cannot be empty")
    try:
        if any(ch in clean for ch in (".", "e", "E")):
            num = float(clean)
            if not math.isfinite(num):
                raise ConfigurationError(
                    f"Validation rule numeric argument must be finite, got '{val}'"
                )
            return num
        return int(clean)
    except ValueError as exc:
        raise ConfigurationError(
            f"Expected numeric validation rule argument, got '{val}'"
        ) from exc


def _parse_size_or_num(val: str) -> int | float | str:
    clean = val.strip()
    if not clean:
        raise ConfigurationError("Numeric validation rule argument cannot be empty")
    if is_size_with_unit(clean):
        try:
            parse_size_to_bytes(clean)
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from exc
        return clean
    return _parse_num(clean)


def _parse_min(v: str) -> MinRule:
    try:
        return MinRule(_parse_size_or_num(v))
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(str(exc)) from exc


def _parse_max(v: str) -> MaxRule:
    try:
        return MaxRule(_parse_size_or_num(v))
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(str(exc)) from exc


def _parse_between(v: str) -> BetweenRule:
    parts = [p.strip() for p in v.split(",")]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ConfigurationError(
            f"between rule requires min and max arguments, e.g. 'between:1,10' (got '{v}')"
        )
    min_val = _parse_size_or_num(parts[0])
    max_val = _parse_size_or_num(parts[1])
    if isinstance(min_val, str) != isinstance(max_val, str):
        raise ConfigurationError(
            f"between rule cannot mix numeric and size-unit arguments (got '{v}')"
        )
    try:
        return BetweenRule(min_val, max_val)
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(str(exc)) from exc


def _parse_unique(v: str) -> UniqueRule:
    parts = [p.strip() for p in v.split(",")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ConfigurationError(
            "unique rule requires table and column arguments, e.g. 'unique:users,email'"
        )
    table = parts[0]
    column = parts[1]
    extra_positional: list[str] = []
    case_insensitive = False
    for extra in parts[2:]:
        if extra.lower() == "ci":
            case_insensitive = True
        else:
            extra_positional.append(extra)

    if len(extra_positional) > 2:
        raise ConfigurationError(
            f"unique rule accepts at most table, column, ignore_id, and id_column arguments (got '{v}')"
        )

    ignore_id: Any = None
    id_column: str | None = None
    if len(extra_positional) >= 1:
        raw_ignore = extra_positional[0]
        if raw_ignore.lower() not in {"", "null", "none"}:
            ignore_id = raw_ignore
    if len(extra_positional) == 2:
        if not extra_positional[1]:
            raise ConfigurationError(
                f"unique rule id_column argument must not be empty (got '{v}')"
            )
        id_column = extra_positional[1]

    return UniqueRule(
        table=table,
        column=column,
        ignore_id=ignore_id,
        id_column=id_column,
        case_insensitive=case_insensitive,
    )


def _parse_exists(v: str) -> ExistsRule:
    parts = [p.strip() for p in v.split(",")]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ConfigurationError(
            f"exists rule requires table and column arguments, e.g. 'exists:users,id' (got '{v}')"
        )
    return ExistsRule(table=parts[0], column=parts[1])


def _parse_in_values(v: str) -> list[str]:
    values = [x.strip() for x in v.split(",") if x.strip()]
    if not values:
        raise ConfigurationError(
            f"in/not_in rule requires at least one allowed/disallowed value (got '{v}')"
        )
    return values


def _parse_in(v: str) -> InRule:
    return InRule(_parse_in_values(v))


def _parse_not_in(v: str) -> NotInRule:
    return NotInRule(_parse_in_values(v))


def _parse_regex(v: str) -> RegexRule:
    pattern = v.strip()
    if not pattern:
        raise ConfigurationError("regex rule requires a non-empty pattern argument")
    return RegexRule(pattern)


def _parse_email(v: str = "") -> EmailRule:
    if v:
        return EmailRule(lowercase=(v.strip().lower() in ("lowercase", "ci", "lc")))
    return EmailRule()


def _parse_image(v: str = "") -> ImageRule:
    if not v:
        return ImageRule()
    opt = v.strip().lower()
    if opt in ("allow_svg", "svg"):
        return ImageRule(allow_svg=True)
    raise ConfigurationError(
        f"Unsupported image rule option '{v}'. Expected no arguments or 'allow_svg'."
    )


def _parse_mimes(v: str) -> MimesRule:
    values = [x.strip() for x in v.split(",") if x.strip()]
    if not values:
        raise ConfigurationError(
            f"mimes rule requires at least one file type argument, e.g. 'mimes:jpg,png' (got '{v}')"
        )
    return MimesRule(values)


def _parse_mimetypes(v: str) -> MimeTypesRule:
    values = [x.strip() for x in v.split(",") if x.strip()]
    if not values:
        raise ConfigurationError(
            f"mimetypes rule requires at least one MIME type argument, e.g. 'mimetypes:image/jpeg,image/png' (got '{v}')"
        )
    return MimeTypesRule(values)


def _parse_extensions(v: str) -> ExtensionsRule:
    values = [x.strip() for x in v.split(",") if x.strip()]
    if not values:
        raise ConfigurationError(
            f"extensions rule requires at least one extension argument, e.g. 'extensions:jpg,png' (got '{v}')"
        )
    return ExtensionsRule(values)


_REQUIRED_ARG_RULES: frozenset[str] = frozenset(
    {
        "min",
        "max",
        "between",
        "in",
        "in_",
        "not_in",
        "regex",
        "unique",
        "exists",
        "mimes",
        "mimetypes",
        "extensions",
    }
)


class RuleRegistry:
    """
    Registry for resolving validation rules from names, string expressions,
    or factory functions.
    """

    def __init__(self) -> None:
        self._rules: dict[str, Any] = {}
        self._register_builtins()

    def _register_builtins(self) -> None:
        self.register("required", RequiredRule)
        self.register("nullable", NullableRule)
        self.register("sometimes", SometimesRule)
        self.register("bail", BailRule)
        self.register("str", StrRule)
        self.register("string", StrRule)
        self.register("int", IntRule)
        self.register("integer", IntRule)
        self.register("float", FloatRule)
        self.register("bool", BoolRule)
        self.register("boolean", BoolRule)
        self.register("email", _parse_email)
        self.register("url", UrlRule)
        self.register("file", FileRule)
        self.register("image", _parse_image)
        self.register("mimes", _parse_mimes)
        self.register("mimetypes", _parse_mimetypes)
        self.register("extensions", _parse_extensions)
        self.register("min", _parse_min)
        self.register("max", _parse_max)
        self.register("between", _parse_between)
        self.register("in", _parse_in)
        self.register("in_", _parse_in)
        self.register("not_in", _parse_not_in)
        self.register("regex", _parse_regex)
        self.register("unique", _parse_unique)
        self.register("exists", _parse_exists)

    def register(
        self,
        name: str,
        rule_target: ValidatorRule | type[Any] | Callable[..., Any],
    ) -> None:
        """Register a custom rule by name."""
        self._rules[name.lower()] = rule_target

    def get(self, name: str) -> Any:
        return self._rules.get(name.lower())

    def parse(self, rule_item: Any) -> Any:
        """Parse a single rule definition into a rule instance."""
        # Built-in Python types mapping
        if rule_item is str:
            return StrRule()
        if rule_item is int:
            return IntRule()
        if rule_item is float:
            return FloatRule()
        if rule_item is bool:
            return BoolRule()
        if rule_item is UploadedFile:
            return FileRule()

        # Already an instance of a rule
        if isinstance(rule_item, (ValidatorRule, RequiredRule, NullableRule)) or (
            hasattr(rule_item, "validate") or hasattr(rule_item, "passes")
        ):
            if isinstance(rule_item, type):
                return rule_item()
            return rule_item

        # Callable factory with no args
        if callable(rule_item) and not isinstance(rule_item, type):
            try:
                res = rule_item()
                if hasattr(res, "validate") or hasattr(res, "passes"):
                    return res
            except TypeError:
                pass

        if isinstance(rule_item, str):
            rule_str = rule_item.strip()
            if not rule_str:
                return None

            parts = _split_unescaped(rule_str, ":")
            name = parts[0].strip().lower()
            arg = ":".join(parts[1:]).strip() if len(parts) > 1 else None

            factory = self.get(name)
            if factory is None:
                raise ValueError(f"Unknown validation rule '{name}'")

            if arg is not None:
                if name in _REQUIRED_ARG_RULES and not arg:
                    raise ConfigurationError(
                        f"Validation rule '{name}' requires a non-empty argument"
                    )
                return factory(arg)
            else:
                if name in _REQUIRED_ARG_RULES:
                    raise ConfigurationError(
                        f"Validation rule '{name}' requires an argument"
                    )
                try:
                    return factory() if callable(factory) else factory
                except TypeError as exc:
                    raise ConfigurationError(
                        f"Validation rule '{name}' requires valid arguments: {exc}"
                    ) from exc

        raise TypeError(f"Unsupported validation rule type: {type(rule_item)}")

    def parse_rules(self, rules_input: str | Sequence[Any]) -> list[Any]:
        """Parse a pipe-separated string or ordered sequence of rules into a list of rule instances."""
        if isinstance(rules_input, (set, frozenset)):
            raise TypeError(
                "Validation rules cannot be an unordered set; use a pipe-delimited string or list/tuple."
            )
        if isinstance(rules_input, str):
            raw_list = [
                r.strip() for r in _split_unescaped(rules_input, "|") if r.strip()
            ]
        else:
            raw_list = list(rules_input)

        parsed: list[Any] = []
        for item in raw_list:
            rule = self.parse(item)
            if rule is not None:
                parsed.append(rule)
        return parsed


default_registry = RuleRegistry()


def register_rule(
    name: str,
    rule_target: ValidatorRule | type[Any] | Callable[..., Any],
) -> None:
    """Public helper to register a custom rule with default registry."""
    default_registry.register(name, rule_target)


__all__ = ["RuleRegistry", "default_registry", "register_rule"]
