from __future__ import annotations

from typing import Any, ClassVar


class RequiredRule:
    """
    Validates that a field is present, not None, not an empty string,
    not whitespace-only, and not an empty collection.
    """

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if field not in data:
            return False
        if value is None:
            return False
        if isinstance(value, str) and not value.strip():
            return False
        return not (isinstance(value, (list, dict, set, tuple)) and len(value) == 0)

    def message(self, field: str) -> str:
        return f"The {field} field is required."


class NullableRule:
    """
    Allows a field to be null or empty. When present and the field value
    is None or empty string, subsequent validation rules for that field are skipped.
    """

    is_nullable_rule: ClassVar[bool] = True

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        return True

    def message(self, field: str) -> str:
        return f"The {field} field may be null."


class SometimesRule:
    """
    Skips validation on a field when its key is absent from the input payload.
    When the key is present (including None or empty string), remaining rules run normally.
    """

    is_sometimes_rule: ClassVar[bool] = True

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        return True

    def message(self, field: str) -> str:
        return f"The {field} field is optional when omitted."


def required() -> RequiredRule:
    """Helper to instantiate RequiredRule."""
    return RequiredRule()


def nullable() -> NullableRule:
    """Helper to instantiate NullableRule."""
    return NullableRule()


def sometimes() -> SometimesRule:
    """Helper to instantiate SometimesRule."""
    return SometimesRule()


__all__ = [
    "NullableRule",
    "RequiredRule",
    "SometimesRule",
    "nullable",
    "required",
    "sometimes",
]
