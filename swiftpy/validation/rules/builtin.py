from __future__ import annotations

import math
import re
import urllib.parse
from collections.abc import Awaitable, Sequence
from typing import Any, ClassVar, overload

from swiftpy.core.config import ConfigurationError
from swiftpy.filesystem.uploads.uploaded_file import UploadedFile
from swiftpy.filesystem.uploads.validators import (
    inspect_uploaded_file_size,
    is_size_with_unit,
    parse_size_to_bytes,
)

# Strict RFC-compliant email regex patterns
_LOCAL_PART_REGEX = re.compile(
    r"^[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+)*$"
)
_DOMAIN_LABEL_REGEX = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")

# ASCII-only integer and finite float regexes
_INT_REGEX = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_REGEX = re.compile(
    r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
)


class StrRule:
    """Validates that a field is a string."""

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        return isinstance(value, str) and not isinstance(value, bool)

    def message(self, field: str) -> str:
        return f"The {field} field must be a string."


class IntRule:
    """Validates that a field is an integer or coercible integer string."""

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return True
        if isinstance(value, str):
            clean = value.strip()
            return bool(_INT_REGEX.fullmatch(clean))
        return False

    def message(self, field: str) -> str:
        return f"The {field} field must be an integer."


class FloatRule:
    """Validates that a field is a finite float, integer, or numeric float string."""

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return math.isfinite(value)
        if isinstance(value, str):
            clean = value.strip()
            if not _FLOAT_REGEX.fullmatch(clean):
                return False
            try:
                val = float(clean)
                return math.isfinite(val)
            except (ValueError, TypeError):
                return False
        return False

    def message(self, field: str) -> str:
        return f"The {field} field must be a float."


class BoolRule:
    """Validates that a field is a boolean value or boolean-like token."""

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if isinstance(value, bool):
            return True
        if isinstance(value, int) and value in (0, 1):
            return True
        return isinstance(value, str) and value.strip().lower() in (
            "true",
            "false",
            "1",
            "0",
        )

    def message(self, field: str) -> str:
        return f"The {field} field must be a boolean."


class EmailRule:
    """Validates that a field is a well-formed email address."""

    def __init__(self, lowercase: bool = False) -> None:
        self.lowercase = lowercase

    def normalize(self, value: str) -> str:
        val = value.strip()
        if "@" in val:
            local, domain = val.rsplit("@", 1)
            if self.lowercase:
                return f"{local.lower()}@{domain.lower()}"
            return f"{local}@{domain.lower()}"
        return val

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if not isinstance(value, str) or isinstance(value, bool):
            return False
        val = value.strip()
        if len(val) > 254 or ".." in val:
            return False
        if val.count("@") != 1:
            return False
        local, domain = val.split("@")
        if not local or len(local) > 64 or not _LOCAL_PART_REGEX.fullmatch(local):
            return False
        if not domain or len(domain) > 253:
            return False
        labels = domain.split(".")
        if len(labels) < 2:
            return False
        for label in labels:
            if not _DOMAIN_LABEL_REGEX.fullmatch(label):
                return False
        return True

    def message(self, field: str) -> str:
        return f"The {field} field must be a valid email address."


class UrlRule:
    """Validates that a field is a valid HTTP or HTTPS URL."""

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if not isinstance(value, str) or isinstance(value, bool):
            return False
        val = value.strip()
        if len(val) > 2048:
            return False
        try:
            parsed = urllib.parse.urlparse(val)
            return bool(parsed.scheme in ("http", "https") and parsed.netloc)
        except (ValueError, TypeError):
            return False

    def message(self, field: str) -> str:
        return f"The {field} field must be a valid URL."


def _resolve_size_bound(
    raw_val: float | str,
    *,
    param_name: str,
) -> tuple[float, int, str | None]:
    if isinstance(raw_val, bool):
        raise TypeError(f"{param_name} cannot be a boolean")
    if isinstance(raw_val, (int, float)):
        if not math.isfinite(raw_val):
            raise ValueError(f"{param_name} must be finite, got {raw_val!r}")
        return raw_val, int(raw_val * 1024), None
    if isinstance(raw_val, str):
        clean = raw_val.strip()
        if not clean or not is_size_with_unit(clean):
            raise ValueError(
                f"Invalid size specification for {param_name}: '{raw_val}'"
            )
        byte_limit = parse_size_to_bytes(clean)
        return float(byte_limit), byte_limit, clean
    raise TypeError(
        f"{param_name} must be a number or size string, got {type(raw_val).__name__}"
    )


async def _check_uploaded_file_size(
    uploaded: UploadedFile,
    *,
    min_bytes: int | None = None,
    max_bytes: int | None = None,
) -> bool:
    sizes = await inspect_uploaded_file_size(uploaded)
    if sizes is None:
        return False
    _declared_size, real_size = sizes
    if min_bytes is not None and real_size < min_bytes:
        return False
    return not (max_bytes is not None and real_size > max_bytes)


class MinRule:
    """Validates minimum length for strings/collections, numeric value, or UploadedFile size."""

    def __init__(self, min_val: float | str) -> None:
        resolved_val, min_bytes, size_label = _resolve_size_bound(
            min_val, param_name="min_val"
        )
        self.min_val: float = resolved_val
        self._min_bytes: int = min_bytes
        self._size_label: str | None = size_label

    @overload
    def validate(
        self, field: str, value: UploadedFile, data: dict[str, Any]
    ) -> Awaitable[bool]: ...

    @overload
    def validate(
        self,
        field: str,
        value: float | str | list[Any] | dict[Any, Any] | set[Any] | tuple[Any, ...],
        data: dict[str, Any],
    ) -> bool: ...

    @overload
    def validate(
        self, field: str, value: Any, data: dict[str, Any]
    ) -> bool | Awaitable[bool]: ...

    def validate(
        self, field: str, value: Any, data: dict[str, Any]
    ) -> bool | Awaitable[bool]:
        if isinstance(value, UploadedFile):
            return _check_uploaded_file_size(value, min_bytes=self._min_bytes)
        if self._size_label is not None:
            return False
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return value >= self.min_val
        if isinstance(value, (str, list, dict, set, tuple)):
            return len(value) >= self.min_val
        return False

    def file_message(self, field: str) -> str:
        if self._size_label is not None:
            return f"The {field} field must be at least {self._size_label}."
        return f"The {field} field must be at least {self.min_val} kilobytes."

    def message(self, field: str) -> str:
        if self._size_label is not None:
            return f"The {field} field must be at least {self._size_label}."
        return f"The {field} field must be at least {self.min_val}."


class MaxRule:
    """Validates maximum length for strings/collections, numeric value, or UploadedFile size."""

    def __init__(self, max_val: float | str) -> None:
        resolved_val, max_bytes, size_label = _resolve_size_bound(
            max_val, param_name="max_val"
        )
        self.max_val: float = resolved_val
        self._max_bytes: int = max_bytes
        self._size_label: str | None = size_label

    @overload
    def validate(
        self, field: str, value: UploadedFile, data: dict[str, Any]
    ) -> Awaitable[bool]: ...

    @overload
    def validate(
        self,
        field: str,
        value: float | str | list[Any] | dict[Any, Any] | set[Any] | tuple[Any, ...],
        data: dict[str, Any],
    ) -> bool: ...

    @overload
    def validate(
        self, field: str, value: Any, data: dict[str, Any]
    ) -> bool | Awaitable[bool]: ...

    def validate(
        self, field: str, value: Any, data: dict[str, Any]
    ) -> bool | Awaitable[bool]:
        if isinstance(value, UploadedFile):
            return _check_uploaded_file_size(value, max_bytes=self._max_bytes)
        if self._size_label is not None:
            return False
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return value <= self.max_val
        if isinstance(value, (str, list, dict, set, tuple)):
            return len(value) <= self.max_val
        return False

    def file_message(self, field: str) -> str:
        if self._size_label is not None:
            return f"The {field} field must not be greater than {self._size_label}."
        return f"The {field} field must not be greater than {self.max_val} kilobytes."

    def message(self, field: str) -> str:
        if self._size_label is not None:
            return f"The {field} field must not be greater than {self._size_label}."
        return f"The {field} field must not be greater than {self.max_val}."


class BetweenRule:
    """Validates that a value, length, or UploadedFile size is within an inclusive range."""

    def __init__(self, min_val: float | str, max_val: float | str) -> None:
        resolved_min, min_bytes, min_label = _resolve_size_bound(
            min_val, param_name="min_val"
        )
        resolved_max, max_bytes, max_label = _resolve_size_bound(
            max_val, param_name="max_val"
        )
        if (min_label is not None) != (max_label is not None):
            raise ValueError(
                "BetweenRule cannot mix numeric and size-unit bounds."
            )
        if min_label is not None:
            if min_bytes > max_bytes:
                raise ValueError(
                    f"min_val ({min_label}) cannot be greater than max_val ({max_label})"
                )
        elif resolved_min > resolved_max:
            raise ValueError(
                f"min_val ({resolved_min}) cannot be greater than max_val ({resolved_max})"
            )
        self.min_val: float = resolved_min
        self.max_val: float = resolved_max
        self._min_bytes: int = min_bytes
        self._max_bytes: int = max_bytes
        self._min_label: str | None = min_label
        self._max_label: str | None = max_label

    @overload
    def validate(
        self, field: str, value: UploadedFile, data: dict[str, Any]
    ) -> Awaitable[bool]: ...

    @overload
    def validate(
        self,
        field: str,
        value: float | str | list[Any] | dict[Any, Any] | set[Any] | tuple[Any, ...],
        data: dict[str, Any],
    ) -> bool: ...

    @overload
    def validate(
        self, field: str, value: Any, data: dict[str, Any]
    ) -> bool | Awaitable[bool]: ...

    def validate(
        self, field: str, value: Any, data: dict[str, Any]
    ) -> bool | Awaitable[bool]:
        if isinstance(value, UploadedFile):
            return _check_uploaded_file_size(
                value, min_bytes=self._min_bytes, max_bytes=self._max_bytes
            )
        if self._min_label is not None:
            return False
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return self.min_val <= value <= self.max_val
        if isinstance(value, (str, list, dict, set, tuple)):
            return self.min_val <= len(value) <= self.max_val
        return False

    def file_message(self, field: str) -> str:
        if self._min_label is not None and self._max_label is not None:
            return (
                f"The {field} field must be between {self._min_label} "
                f"and {self._max_label}."
            )
        return (
            f"The {field} field must be between {self.min_val} "
            f"and {self.max_val} kilobytes."
        )

    def message(self, field: str) -> str:
        if self._min_label is not None and self._max_label is not None:
            return (
                f"The {field} field must be between {self._min_label} "
                f"and {self._max_label}."
            )
        return f"The {field} field must be between {self.min_val} and {self.max_val}."


class InRule:
    """Validates that a field value exists within an allowed list of values."""

    def __init__(self, values: Sequence[Any] | set[Any]) -> None:
        self.values = list(values)
        self._str_values = {str(v) for v in self.values if not isinstance(v, bool)}
        self._bool_values = {v for v in self.values if isinstance(v, bool)}

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if isinstance(value, bool):
            return value in self._bool_values
        for v in self.values:
            if not isinstance(v, bool) and value == v:
                return True
        if isinstance(value, (str, int)):
            return str(value) in self._str_values
        return False

    def message(self, field: str) -> str:
        return f"The selected {field} is invalid."


class NotInRule:
    """Validates that a field value does not exist within a forbidden list of values."""

    def __init__(self, values: Sequence[Any] | set[Any]) -> None:
        self.values = list(values)
        self._str_values = {str(v) for v in self.values if not isinstance(v, bool)}
        self._bool_values = {v for v in self.values if isinstance(v, bool)}

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if isinstance(value, bool):
            return value not in self._bool_values
        for v in self.values:
            if not isinstance(v, bool) and value == v:
                return False
        if isinstance(value, (str, int)):
            return str(value) not in self._str_values
        return True

    def message(self, field: str) -> str:
        return f"The selected {field} is invalid."


class RegexRule:
    """Validates that a field value matches a specific regular expression."""

    def __init__(self, pattern: str | re.Pattern[str]) -> None:
        if isinstance(pattern, re.Pattern):
            self.pattern: re.Pattern[str] = pattern
        else:
            try:
                self.pattern = re.compile(pattern)
            except re.error as exc:
                raise ConfigurationError(
                    f"Invalid regular expression pattern '{pattern}': {exc}"
                ) from exc

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            return False
        try:
            return bool(self.pattern.search(str(value)))
        except re.error:
            return False

    def message(self, field: str) -> str:
        return f"The {field} field format is invalid."


class BailRule:
    """Marker rule instructing Validator to stop validating a field after its first failure."""

    is_bail_rule: ClassVar[bool] = True

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        return True

    def message(self, field: str) -> str:
        return ""


# Rule factories
def str_() -> StrRule:
    return StrRule()


def string() -> StrRule:
    return StrRule()


def int_() -> IntRule:
    return IntRule()


def integer() -> IntRule:
    return IntRule()


def float_() -> FloatRule:
    return FloatRule()


def bool_() -> BoolRule:
    return BoolRule()


def boolean() -> BoolRule:
    return BoolRule()


def email(lowercase: bool = False) -> EmailRule:
    return EmailRule(lowercase=lowercase)


def url() -> UrlRule:
    return UrlRule()


def min_(val: float | str) -> MinRule:
    return MinRule(val)


def max_(val: float | str) -> MaxRule:
    return MaxRule(val)


def between(min_val: float | str, max_val: float | str) -> BetweenRule:
    return BetweenRule(min_val, max_val)


def in_(values: Sequence[Any] | set[Any]) -> InRule:
    return InRule(values)


def not_in(values: Sequence[Any] | set[Any]) -> NotInRule:
    return NotInRule(values)


def regex(pattern: str | re.Pattern[str]) -> RegexRule:
    return RegexRule(pattern)


def bail() -> BailRule:
    return BailRule()


__all__ = [
    "BailRule",
    "BetweenRule",
    "BoolRule",
    "EmailRule",
    "FloatRule",
    "InRule",
    "IntRule",
    "MaxRule",
    "MinRule",
    "NotInRule",
    "RegexRule",
    "StrRule",
    "UrlRule",
    "bail",
    "between",
    "bool_",
    "boolean",
    "email",
    "float_",
    "in_",
    "int_",
    "integer",
    "max_",
    "min_",
    "not_in",
    "regex",
    "str_",
    "string",
    "url",
]
