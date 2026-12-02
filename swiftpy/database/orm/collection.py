from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any, Self, SupportsIndex, TypeGuard, overload

if TYPE_CHECKING:
    from uuid import UUID

    from swiftpy.database.orm.model import Model

type _KeyLookupInput = Iterable[Any] | Model | int | str | UUID | None

_MISSING = object()
_CONTAINS_OPERATORS = frozenset(
    {"=", "==", "===", "!=", "<>", "!==", "<", ">", "<=", ">=", "in", "not in"}
)


def _is_model(obj: Any) -> TypeGuard[Model]:
    return getattr(type(obj), "_is_swiftpy_model", False) is True


def _is_non_string_iterable(value: Any) -> TypeGuard[Iterable[Any]]:
    return isinstance(value, Iterable) and not isinstance(
        value, (str, bytes, bytearray, memoryview)
    )


def _pk_key_token(val: Any, *, strict: bool = False) -> tuple[Any, ...]:
    if strict:
        return ("strict", type(val), val)
    if isinstance(val, bool):
        return ("bool", val)
    return ("val", val)


def _model_identity(model: Model, *, strict: bool = False) -> tuple[Any, ...]:
    pk = model.get_primary_key()
    if pk is None:
        return ("_unsaved", id(model))
    if strict:
        return ("saved_strict", type(model), type(pk), pk)
    if isinstance(pk, bool):
        return ("saved_bool", type(model), pk)
    return ("saved", type(model), pk)


class _SeenTracker:
    """Tracks seen keys in O(1) for hashable keys with linear fallback for unhashables."""

    def __init__(self) -> None:
        self._hashed: set[Any] = set()
        self._unhashed: list[Any] = []

    def add_if_new(self, token: Any) -> bool:
        try:
            if token in self._hashed:
                return False
            self._hashed.add(token)
            return True
        except TypeError:
            if any(existing == token for existing in self._unhashed):
                return False
            self._unhashed.append(token)
            return True

    def contains(self, token: Any) -> bool:
        try:
            return token in self._hashed
        except TypeError:
            return any(existing == token for existing in self._unhashed)


def _build_model_identity_tracker(
    items: Iterable[Model], *, method: str
) -> _SeenTracker:
    if not _is_non_string_iterable(items) or _is_model(items):
        raise TypeError(
            f"{method}() expects an iterable of Model instances, got {type(items).__name__}."
        )
    tracker = _SeenTracker()
    for item in items:
        if not _is_model(item):
            raise TypeError(
                f"{method}() items must be Model instances, got {type(item).__name__}."
            )
        tracker.add_if_new(_model_identity(item))
    return tracker


def _build_key_tracker(keys: Any) -> _SeenTracker:
    tracker = _SeenTracker()
    raw_items: list[Any] = (
        list(keys)
        if _is_non_string_iterable(keys) and not _is_model(keys)
        else [keys]
    )
    for k in raw_items:
        val = k.get_primary_key() if _is_model(k) else k
        if val is not None:
            tracker.add_if_new(_pk_key_token(val))
    return tracker


def _flatten_field_names(attributes: tuple[str | Sequence[str], ...]) -> list[str]:
    flattened: list[str] = []
    for entry in attributes:
        if isinstance(entry, str):
            flattened.append(entry)
        elif isinstance(entry, Sequence) and not isinstance(
            entry, (bytes, bytearray, memoryview)
        ):
            for item in entry:
                if not isinstance(item, str):
                    raise TypeError(
                        f"Attribute name must be a str, got {type(item).__name__}."
                    )
                flattened.append(item)
        else:
            raise TypeError(
                f"Attribute name must be a str or sequence of str, got {type(entry).__name__}."
            )
    return flattened


def _compare_attr(lhs: Any, operator: str, rhs: Any) -> bool:
    if operator in {"in", "not in"}:
        if not _is_non_string_iterable(rhs):
            raise TypeError(
                f"Operator '{operator}' in contains() requires a non-string iterable."
            )
        if lhs is _MISSING:
            return False
        matched = any(lhs == item for item in rhs)
        return matched if operator == "in" else not matched

    if lhs is _MISSING:
        return False

    if operator in {"=", "=="}:
        return bool(lhs == rhs)
    if operator == "===":
        return type(lhs) is type(rhs) and bool(lhs == rhs)
    if operator in {"!=", "<>"}:
        return bool(lhs != rhs)
    if operator == "!==":
        return type(lhs) is not type(rhs) or bool(lhs != rhs)

    if lhs is None or rhs is None:
        return False
    if operator == "<":
        return bool(lhs < rhs)
    if operator == ">":
        return bool(lhs > rhs)
    if operator == "<=":
        return bool(lhs <= rhs)
    if operator == ">=":
        return bool(lhs >= rhs)
    return False


class ModelCollection[T: Model](list[T]):
    """Typed collection of ORM Model instances with Eloquent-inspired helper methods."""

    @overload
    def contains(self, key: Callable[[T], Any], /) -> bool: ...

    @overload
    def contains(
        self,
        key: str,
        operator: Any,
        value: Any = _MISSING,
    ) -> bool: ...

    @overload
    def contains(self, key: object, /) -> bool: ...

    def contains(
        self,
        key: object,
        operator: Any = _MISSING,
        value: Any = _MISSING,
    ) -> bool:
        """Determine whether a model, primary key, or matching attribute exists."""
        if operator is _MISSING and value is _MISSING:
            if key is None:
                return False
            if callable(key):
                return any(bool(key(item)) for item in self)
            if _is_model(key):
                target = _model_identity(key)
                return any(_model_identity(item) == target for item in self)
            target_pk = _pk_key_token(key)
            return any(
                (pk := item.get_primary_key()) is not None
                and _pk_key_token(pk) == target_pk
                for item in self
            )

        if not isinstance(key, str):
            raise TypeError(
                f"contains() attribute name must be a str, got {type(key).__name__}."
            )
        if key.startswith("_"):
            raise ValueError(
                f"contains() does not allow private or dunder attribute '{key}'."
            )

        if value is _MISSING:
            return any(getattr(item, key, _MISSING) == operator for item in self)

        if not isinstance(operator, str):
            raise TypeError(
                f"contains() operator must be a str, got {type(operator).__name__}."
            )
        op = " ".join(operator.strip().lower().split())
        if op not in _CONTAINS_OPERATORS:
            raise ValueError(f"Unsupported contains() operator: {operator!r}.")
        if op in {"in", "not in"} and not _is_non_string_iterable(value):
            raise TypeError(
                f"Operator '{op}' in contains() requires a non-string iterable."
            )
        return any(
            _compare_attr(getattr(item, key, _MISSING), op, value) for item in self
        )

    def diff(self, items: Iterable[Model]) -> ModelCollection[T]:
        """Return models in this collection that are not present in ``items``."""
        excluded = _build_model_identity_tracker(items, method="diff")
        return ModelCollection(
            item for item in self if not excluded.contains(_model_identity(item))
        )

    def except_(self, keys: _KeyLookupInput) -> ModelCollection[T]:
        """Return all models whose primary keys are not in ``keys``."""
        if keys is None:
            return ModelCollection(self)
        excluded = _build_key_tracker(keys)
        return ModelCollection(
            item
            for item in self
            if (pk := item.get_primary_key()) is None
            or not excluded.contains(_pk_key_token(pk))
        )

    def intersect(self, items: Iterable[Model]) -> ModelCollection[T]:
        """Return models in this collection that are also present in ``items``."""
        allowed = _build_model_identity_tracker(items, method="intersect")
        return ModelCollection(
            item for item in self if allowed.contains(_model_identity(item))
        )

    def only(self, keys: _KeyLookupInput) -> ModelCollection[T]:
        """Return all models whose primary keys are in ``keys``."""
        if keys is None:
            return ModelCollection(self)
        allowed = _build_key_tracker(keys)
        return ModelCollection(
            item
            for item in self
            if (pk := item.get_primary_key()) is not None
            and allowed.contains(_pk_key_token(pk))
        )

    def make_visible(self, *attributes: str | Sequence[str]) -> Self:
        """Temporarily make the specified fields visible on every model in the collection."""
        flat = _flatten_field_names(attributes)
        for item in self:
            item.make_visible(*flat)
        return self

    def make_hidden(self, *attributes: str | Sequence[str]) -> Self:
        """Temporarily hide the specified fields on every model in the collection."""
        flat = _flatten_field_names(attributes)
        for item in self:
            item.make_hidden(*flat)
        return self

    def unique(
        self,
        key: str | Callable[[T], Any] | None = None,
        strict: bool = False,
    ) -> ModelCollection[T]:
        """Return unique models preserving the first occurrence."""
        if key is not None and not isinstance(key, str) and not callable(key):
            raise TypeError(
                "unique() key must be None, a field name string, or a callable."
            )
        if isinstance(key, str) and key.startswith("_"):
            raise ValueError(
                f"unique() does not allow private or dunder attribute '{key}'."
            )

        tracker = _SeenTracker()
        result: list[T] = []
        for item in self:
            if key is None:
                token = _model_identity(item, strict=strict)
            elif isinstance(key, str):
                token = _pk_key_token(getattr(item, key, None), strict=strict)
            else:
                token = _pk_key_token(key(item), strict=strict)
            if tracker.add_if_new(token):
                result.append(item)
        return ModelCollection(result)

    def to_dict(self, include_hidden: bool = False) -> list[dict[str, Any]]:
        """Serialize every model in the collection to a list of dictionaries."""
        return [item.to_dict(include_hidden=include_hidden) for item in self]

    def copy(self) -> ModelCollection[T]:
        """Return a shallow copy of this ModelCollection."""
        return ModelCollection(self)

    @overload
    def __getitem__(self, index: SupportsIndex) -> T: ...

    @overload
    def __getitem__(self, index: slice) -> ModelCollection[T]: ...

    def __getitem__(self, index: SupportsIndex | slice) -> T | ModelCollection[T]:
        if isinstance(index, slice):
            return ModelCollection(super().__getitem__(index))
        return super().__getitem__(index)


__all__ = ["ModelCollection"]
