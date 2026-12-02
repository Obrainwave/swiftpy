from __future__ import annotations

import copy
import inspect
from collections.abc import (
    Awaitable,
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NoReturn, Self, cast, overload

from swiftpy.database.identifiers import quote_identifier, validate_identifier
from swiftpy.database.orm.collection import ModelCollection
from swiftpy.database.orm.registry import _MODEL_REGISTRY
from swiftpy.database.query_builder import Column, Query, QueryError, Raw
from swiftpy.database.transaction import db
from swiftpy.support.strings import snake_case

if TYPE_CHECKING:
    from swiftpy.database.orm.model import Model, ModelQueryBuilder
    from swiftpy.database.pagination import Paginator, SimplePaginator
    from swiftpy.database.query_builder import QueryBuilder
    from swiftpy.schemas.base import BaseSchema


_MISSING = object()
_CHUNK_SIZE = 1000


def _chunk_list[T](items: list[T], chunk_size: int = _CHUNK_SIZE) -> list[list[T]]:
    return [items[i : i + chunk_size] for i in range(0, len(items), chunk_size)]


def _hydrate_chaperone(parent: Model, child: Model, inverse_name: str) -> None:
    if inverse_name in child.__fields__:
        raise ValueError(
            f"chaperone() inverse relation '{inverse_name}' collides with column "
            f"'{inverse_name}' on {child.__class__.__name__}; pass an explicit relation_name."
        )
    child._loaded_relations[inverse_name] = parent
    if inverse_name not in child.__relations_config__:
        object.__setattr__(child, inverse_name, parent)


def _apply_probe_constraints(
    probe: ModelQueryBuilder[Any],
    constraints: Sequence[Callable[[ModelQueryBuilder[Any]], Any]],
) -> ModelQueryBuilder[Any]:
    for cb in constraints:
        res = cb(probe)
        if res is not None and res is not probe and hasattr(res, "builder"):
            probe = res
    return probe


async def _fetch_partitioned_rows(
    chunk_query: ModelQueryBuilder[Any],
    partition_column: str,
    limit_value: int | None,
    offset_value: int | None,
) -> list[dict[str, Any]]:
    inner = chunk_query.clone()
    if inner.builder._order_random:
        over_order = "ORDER BY RANDOM()"
    elif inner.builder._order_column:
        over_order = f"ORDER BY {inner.builder._order_column} {inner.builder._order_direction}"
    else:
        over_order = "ORDER BY (SELECT NULL)"

    inner.builder._order_column = None
    inner.builder._order_name = None
    inner.builder._order_random = False
    inner.builder._limit_value = None
    inner.builder._offset_value = None
    inner.builder.add_select(
        Raw(
            f'ROW_NUMBER() OVER (PARTITION BY {quote_identifier(partition_column, allow_wildcard=False)} '
            f'{over_order}) AS "__sp_rn"'
        )
    )
    inner_sql, inner_bindings = inner.to_sql(1)
    bindings = list(inner_bindings)
    idx = len(bindings) + 1
    conditions: list[str] = []
    off = offset_value or 0
    if off > 0:
        conditions.append(f'"__sp_rn" > ${idx}')
        bindings.append(off)
        idx += 1
    if limit_value is not None:
        conditions.append(f'"__sp_rn" <= ${idx}')
        bindings.append(off + limit_value)

    where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    outer_sql = (
        f'SELECT * FROM ({inner_sql}) AS "__sp_part"{where_clause} '
        'ORDER BY "__sp_rn" ASC'
    )
    conn = await inner.builder._connection()
    try:
        raw_rows = await conn.fetch(outer_sql, *bindings)
    finally:
        await inner.builder._release(conn)

    cleaned: list[dict[str, Any]] = []
    for raw_row in raw_rows:
        row_dict = dict(raw_row)
        row_dict.pop("__sp_rn", None)
        cleaned.append(row_dict)
    return cleaned


@dataclass(frozen=True, slots=True)
class _PivotHydrationSpec:
    pivot_table: str
    accessor: str
    alias_to_column: tuple[tuple[str, str], ...]
    explicit_accessor: bool = False


class Pivot:
    """Container for pivot-table attributes attached to a BelongsToMany related model."""

    def __init__(self, attributes: Mapping[str, Any] | None = None) -> None:
        self._attributes: dict[str, Any] = dict(attributes or {})

    def __getattr__(self, name: str) -> Any:
        attrs = object.__getattribute__(self, "_attributes")
        if name in attrs:
            return attrs[name]
        raise AttributeError(f"'Pivot' object has no attribute '{name}'")

    def __contains__(self, key: object) -> bool:
        return key in self._attributes

    def __getitem__(self, key: str) -> Any:
        return self._attributes[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._attributes.get(key, default)

    def to_dict(self) -> dict[str, Any]:
        return dict(self._attributes)

    def __repr__(self) -> str:
        return f"Pivot({self._attributes!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Pivot):
            return self._attributes == other._attributes
        if isinstance(other, Mapping):
            return self._attributes == dict(other)
        return NotImplemented


def _pop_pivot_attrs_from_row(
    row: dict[str, Any], spec: _PivotHydrationSpec
) -> dict[str, Any]:
    pivot_attrs: dict[str, Any] = {}
    for alias, col_name in spec.alias_to_column:
        if alias in row:
            pivot_attrs[col_name] = row.pop(alias)
    return pivot_attrs


def _attach_pivot_attrs(
    instance: Model,
    accessor: str,
    pivot_attrs: Mapping[str, Any],
    *,
    explicit_accessor: bool = False,
) -> None:
    pivot = Pivot(pivot_attrs)
    instance._pivots[accessor] = pivot
    if accessor in instance.__fields__ or accessor in instance.__relations_config__:
        if explicit_accessor:
            raise ValueError(
                f"Pivot accessor '{accessor}' collides with an existing field or relation on {instance.__class__.__name__}."
            )
        return
    object.__setattr__(instance, accessor, pivot)


def _flatten_pivot_columns(columns: tuple[str | Sequence[str], ...]) -> list[str]:
    flat: list[str] = []
    for item in columns:
        if isinstance(item, str):
            flat.append(validate_identifier(item, allow_dotted=False, allow_wildcard=False))
        elif isinstance(item, Sequence):
            for col in item:
                if not isinstance(col, str):
                    raise TypeError(
                        f"with_pivot() column names must be str, got {type(col).__name__}."
                    )
                flat.append(
                    validate_identifier(col, allow_dotted=False, allow_wildcard=False)
                )
        else:
            raise TypeError(
                f"with_pivot() expects str or sequence of str, got {type(item).__name__}."
            )
    return flat


def _has_selected_column(select_cols: Sequence[Any], table: str, col: str) -> bool:
    qualified = f"{table}.{col}"
    for item in select_cols:
        if isinstance(item, str) and item in (col, qualified, "*", f"{table}.*"):
            return True
    return False


def _qualify_belongs_to_many_columns(
    columns: Sequence[Any], target_table: str
) -> list[Any]:
    qualified: list[Any] = []
    for col in columns:
        if col == "*":
            qualified.append(f"{target_table}.*")
        elif isinstance(col, str) and "." not in col:
            qualified.append(f"{target_table}.{col}")
        else:
            qualified.append(
                Raw(col.sql, list(col.bindings)) if isinstance(col, Raw) else col
            )
    return qualified


class RelationNotLoadedError(RuntimeError):
    """Raised when attempting to synchronously access an un-eager-loaded relationship."""


class LazyLoadingDisabledError(RuntimeError):
    """Raised when attempting to access an unloaded relationship while prevent_lazy_loading is enabled."""


class LoadedList[T: Model](ModelCollection[T]):
    """A ModelCollection of eager-loaded models that can also be directly awaited."""

    def __await__(self) -> Generator[Any, None, Self]:
        async def _resolved() -> Self:
            return self

        return _resolved().__await__()


class Relation[T: Model]:
    """Base relation definition for Active Record Models."""

    def __init__(
        self,
        related_model: str | type[T],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None:
        self._related_cls: type[T] | None = None
        if isinstance(related_model, str):
            self.related_model_name = related_model
        else:
            self.related_model_name = related_model.__name__
            self._related_cls = related_model

        self.foreign_key = foreign_key
        self.local_key = local_key
        self.name: str = ""
        self.owner_cls: type[Model] | None = None
        self._query_modifiers: tuple[
            Callable[[ModelQueryBuilder[Any], Relation[Any]], Any], ...
        ] = ()
        self._pending_attributes: tuple[tuple[str, Any], ...] = ()
        self._chaperone: bool = False
        self._chaperone_relation: str | None = None

    def _clone(self, **overrides: Any) -> Self:
        cloned = copy.copy(self)
        for attr, val in overrides.items():
            setattr(cloned, attr, val)
        return cloned

    def _with_modifier(
        self, modifier: Callable[[ModelQueryBuilder[Any], Relation[Any]], Any]
    ) -> Self:
        return self._clone(_query_modifiers=(*self._query_modifiers, modifier))

    def _apply_modifiers(
        self,
        target_builder: ModelQueryBuilder[Any],
        *,
        owner_cls: type[Model] | None = None,
        include_select: bool = True,
        include_order: bool = True,
        include_limit: bool = True,
    ) -> None:
        if not self._query_modifiers:
            return
        effective_rel: Relation[Any] = (
            self._clone(owner_cls=owner_cls)
            if owner_cls is not None and owner_cls is not self.owner_cls
            else self
        )
        probe = target_builder.model_cls.query()
        for modifier in self._query_modifiers:
            modifier(probe, effective_rel)
        target_builder._merge_constraints_from(
            probe,
            include_select=include_select,
            include_order=include_order,
            include_limit=include_limit,
        )

    def with_attributes(
        self,
        attributes: Mapping[str, Any],
        *,
        as_conditions: bool = True,
    ) -> Self:
        """Bind default attributes for creation and (by default) filter relationship queries."""
        if not isinstance(attributes, Mapping):
            raise TypeError(
                f"with_attributes() expects a mapping, got {type(attributes).__name__}."
            )
        if not isinstance(as_conditions, bool):
            raise TypeError("as_conditions must be a bool.")

        merged = dict(self._pending_attributes)
        items_copy: list[tuple[str, Any]] = []
        for col, val in attributes.items():
            safe_col = validate_identifier(col, allow_dotted=False, allow_wildcard=False)
            merged[safe_col] = val
            items_copy.append((safe_col, val))

        cloned = self._clone(_pending_attributes=tuple(merged.items()))
        if as_conditions and items_copy:
            captured = tuple(items_copy)

            def _apply_attr_conditions(
                q: ModelQueryBuilder[Any], _rel: Relation[Any]
            ) -> None:
                for col_name, cond_val in captured:
                    q.where(col_name, cond_val)

            cloned = cloned._with_modifier(_apply_attr_conditions)
        return cloned

    @overload
    def where(
        self,
        column: Callable[[ModelQueryBuilder[T]], Any],
        /,
        *,
        boolean: str = "AND",
    ) -> Self: ...

    @overload
    def where(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self: ...

    def where(
        self,
        column: str | Callable[[ModelQueryBuilder[T]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        """Constrain the relationship query with a WHERE clause or grouping callback."""
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "where(callback) does not accept operator or value arguments."
                )
            if inspect.iscoroutinefunction(column):
                raise TypeError("WHERE group callback must be synchronous.")
            return self._with_modifier(lambda q, _r: q.where(column, boolean=boolean))
        if operator_or_value is _MISSING:
            raise TypeError(
                "where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            return self._with_modifier(
                lambda q, _r: q.where(column, operator_or_value, boolean=boolean)
            )
        return self._with_modifier(
            lambda q, _r: q.where(column, operator_or_value, value, boolean=boolean)
        )

    @overload
    def or_where(
        self,
        column: Callable[[ModelQueryBuilder[T]], Any],
        /,
    ) -> Self: ...

    @overload
    def or_where(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
    ) -> Self: ...

    def or_where(
        self,
        column: str | Callable[[ModelQueryBuilder[T]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
    ) -> Self:
        """Constrain the relationship query with an OR WHERE clause or grouping callback."""
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "or_where(callback) does not accept operator or value arguments."
                )
            if inspect.iscoroutinefunction(column):
                raise TypeError("WHERE group callback must be synchronous.")
            return self._with_modifier(lambda q, _r: q.or_where(column))
        if operator_or_value is _MISSING:
            raise TypeError(
                "or_where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            return self._with_modifier(lambda q, _r: q.or_where(column, operator_or_value))
        return self._with_modifier(
            lambda q, _r: q.or_where(column, operator_or_value, value)
        )

    def where_group(
        self,
        callback: Callable[[ModelQueryBuilder[T]], Any],
        *,
        boolean: str = "AND",
    ) -> Self:
        if not callable(callback):
            raise TypeError("WHERE group callback must be callable.")
        if inspect.iscoroutinefunction(callback):
            raise TypeError("WHERE group callback must be synchronous.")
        return self._with_modifier(lambda q, _r: q.where_group(callback, boolean=boolean))

    def or_where_group(self, callback: Callable[[ModelQueryBuilder[T]], Any]) -> Self:
        return self.where_group(callback, boolean="OR")

    def where_in(self, column: str, values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any]) -> Self:
        return self._with_modifier(lambda q, _r: q.where_in(column, values))

    def or_where_in(self, column: str, values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any]) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_in(column, values))

    def where_not_in(self, column: str, values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any]) -> Self:
        return self._with_modifier(lambda q, _r: q.where_not_in(column, values))

    def or_where_not_in(self, column: str, values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any]) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_not_in(column, values))

    def where_null(self, column: str) -> Self:
        return self._with_modifier(lambda q, _r: q.where_null(column))

    def or_where_null(self, column: str) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_null(column))

    def where_not_null(self, column: str) -> Self:
        return self._with_modifier(lambda q, _r: q.where_not_null(column))

    def or_where_not_null(self, column: str) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_not_null(column))

    def where_between(
        self, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_between(column, values, boolean=boolean)
        )

    def where_not_between(
        self, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_not_between(column, values, boolean=boolean)
        )

    def or_where_between(self, column: str, values: Sequence[Any]) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_between(column, values))

    def or_where_not_between(self, column: str, values: Sequence[Any]) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_not_between(column, values))

    def where_like(
        self,
        column: str,
        value: str,
        *,
        case_insensitive: bool = False,
        match: str = "contains",
        boolean: str = "AND",
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_like(
                column,
                value,
                case_insensitive=case_insensitive,
                match=match,
                boolean=boolean,
            )
        )

    def or_where_like(
        self,
        column: str,
        value: str,
        *,
        case_insensitive: bool = False,
        match: str = "contains",
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.or_where_like(
                column, value, case_insensitive=case_insensitive, match=match
            )
        )

    def where_ilike(
        self,
        column: str,
        value: str,
        *,
        match: str = "contains",
        boolean: str = "AND",
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_ilike(column, value, match=match, boolean=boolean)
        )

    def or_where_ilike(
        self, column: str, value: str, *, match: str = "contains"
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.or_where_ilike(column, value, match=match)
        )

    def where_column(
        self, first: str, operator: str, second: str, *, boolean: str = "AND"
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_column(first, operator, second, boolean=boolean)
        )

    def or_where_column(self, first: str, operator: str, second: str) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_column(first, operator, second))

    def where_past(self, column: str, *, boolean: str = "AND") -> Self:
        return self._with_modifier(lambda q, _r: q.where_past(column, boolean=boolean))

    def where_future(self, column: str, *, boolean: str = "AND") -> Self:
        return self._with_modifier(lambda q, _r: q.where_future(column, boolean=boolean))

    def or_where_past(self, column: str) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_past(column))

    def or_where_future(self, column: str) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_future(column))

    def where_json_contains(
        self, column: str, value: Any, *, boolean: str = "AND"
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_json_contains(column, value, boolean=boolean)
        )

    def where_json_doesnt_contain(
        self, column: str, value: Any, *, boolean: str = "AND"
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_json_doesnt_contain(column, value, boolean=boolean)
        )

    def where_json_contains_key(self, column: str, *, boolean: str = "AND") -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_json_contains_key(column, boolean=boolean)
        )

    def where_json_doesnt_contain_key(
        self, column: str, *, boolean: str = "AND"
    ) -> Self:
        return self._with_modifier(
            lambda q, _r: q.where_json_doesnt_contain_key(column, boolean=boolean)
        )

    def where_json_length(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        if value is _MISSING:
            return self._with_modifier(
                lambda q, _r: q.where_json_length(column, operator_or_value, boolean=boolean)
            )
        return self._with_modifier(
            lambda q, _r: q.where_json_length(
                column, operator_or_value, value, boolean=boolean
            )
        )

    def where_raw(self, sql: str, bindings: Sequence[Any] | None = None) -> Self:
        return self._with_modifier(lambda q, _r: q.where_raw(sql, bindings))

    def or_where_raw(self, sql: str, bindings: Sequence[Any] | None = None) -> Self:
        return self._with_modifier(lambda q, _r: q.or_where_raw(sql, bindings))

    def order_by(self, column: str, direction: str = "ASC") -> Self:
        return self._with_modifier(lambda q, _r: q.order_by(column, direction))

    def latest(self, column: str = "created_at") -> Self:
        return self._with_modifier(lambda q, _r: q.latest(column))

    def oldest(self, column: str = "created_at") -> Self:
        return self._with_modifier(lambda q, _r: q.oldest(column))

    def in_random_order(self) -> Self:
        return self._with_modifier(lambda q, _r: q.in_random_order())

    def limit(self, value: int) -> Self:
        return self._with_modifier(lambda q, _r: q.limit(value))

    def offset(self, value: int) -> Self:
        return self._with_modifier(lambda q, _r: q.offset(value))

    def take(self, value: int) -> Self:
        return self.limit(value)

    def skip(self, value: int) -> Self:
        return self.offset(value)

    def _resolve_chaperone_name(
        self, owner_cls: type[Model], target_cls: type[Model], fk: str
    ) -> str:
        if self._chaperone_relation is not None:
            return self._chaperone_relation
        matches: list[BelongsTo[Any]] = []
        for rel in getattr(target_cls, "__relations_config__", {}).values():
            if not isinstance(rel, BelongsTo):
                continue
            try:
                rel_target = rel.get_target_model()
            except RuntimeError:
                continue
            if rel_target is owner_cls or issubclass(owner_cls, rel_target):
                rel_fk = rel.foreign_key or f"{snake_case(rel.name)}_id"
                if rel_fk == fk:
                    return rel.name
                matches.append(rel)
        if len(matches) == 1:
            return matches[0].name
        return snake_case(owner_cls.__name__)

    def _resolve_local_key(self, instance_or_cls: Model | type[Model] | None = None) -> str:
        """Resolve local key dynamically from explicit override or owner model primary key."""
        if self.local_key is not None:
            return self.local_key
        if isinstance(instance_or_cls, type):
            return getattr(instance_or_cls, "__primary_key__", "id")
        if instance_or_cls is not None:
            return getattr(instance_or_cls.__class__, "__primary_key__", "id")
        if self.owner_cls is not None:
            return getattr(self.owner_cls, "__primary_key__", "id")
        return "id"

    def _get_target_model_typed(self) -> type[T]:
        """Resolve the typed related Model class for strongly typed query construction."""
        if self._related_cls is not None:
            return self._related_cls
        return cast(type[T], self.get_target_model())

    def get_target_model(self) -> type[Model]:
        """Resolve the related Model class, preferring direct class references and module scope."""
        if self._related_cls is not None:
            return self._related_cls

        candidates = _MODEL_REGISTRY.get(self.related_model_name, {})
        if not candidates:
            raise RuntimeError(
                f"Model '{self.related_model_name}' has not been registered."
            )

        if len(candidates) == 1:
            return next(iter(candidates.values()))

        owner_module = self.owner_cls.__module__ if self.owner_cls else None
        same_module = [c for c in candidates.values() if c.__module__ == owner_module]
        if len(same_module) == 1:
            return same_module[0]

        raise RuntimeError(
            f"Model name '{self.related_model_name}' is ambiguous: {sorted(candidates)}. "
            "Pass the class itself instead of a string."
        )

    async def eager_load(
        self,
        instances: Sequence[Model],
        *,
        columns: Sequence[str] | None = None,
        constraints: Sequence[Callable[[ModelQueryBuilder[Any]], Any]] = (),
    ) -> None:
        """Batch load related models for instances in a single query."""
        raise NotImplementedError

    def build_lazy_query(self, instance: Model) -> ModelQueryBuilder[T]:
        """Construct a query builder scoped to this relationship."""
        raise NotImplementedError

    def _build_query_builder(
        self, instance: Model
    ) -> RelationshipQueryBuilder[T] | SingleRelationshipQueryBuilder[T]:
        """Build the appropriate relationship query builder for an unloaded relation."""
        builder = self.build_lazy_query(instance)
        return RelationshipQueryBuilder(instance, self, builder)

    def query(
        self, instance: Model
    ) -> RelationshipQueryBuilder[T] | SingleRelationshipQueryBuilder[T]:
        """Open a fresh scoped query builder for the given owner model instance."""
        return self._build_query_builder(instance)

    @staticmethod
    def _ensure_lazy_allowed(
        instance: Model, owner: type[Model] | None, relation_name: str
    ) -> None:
        if getattr(instance, "prevent_lazy_loading", False) or getattr(
            owner, "prevent_lazy_loading", False
        ):
            raise LazyLoadingDisabledError(
                f"Lazy loading is disabled on {instance.__class__.__name__}. "
                f"Relation '{relation_name}' must be eager-loaded using with_()."
            )


class ManyRelation[T: Model](Relation[T]):
    """Base descriptor for to-many Active Record relationships."""

    def _build_query_builder(self, instance: Model) -> RelationshipQueryBuilder[T]:
        builder = self.build_lazy_query(instance)
        return RelationshipQueryBuilder(instance, self, builder)

    def query(self, instance: Model) -> RelationshipQueryBuilder[T]:
        """Open a fresh to-many relationship query builder for the given owner model instance."""
        return self._build_query_builder(instance)

    @overload
    def __get__(self, instance: None, owner: type[Model] | None = None) -> Self: ...

    @overload
    def __get__(
        self, instance: Model, owner: type[Model] | None = None
    ) -> RelationshipQueryBuilder[T]: ...

    def __get__(
        self, instance: Model | None, owner: type[Model] | None = None
    ) -> Self | RelationshipQueryBuilder[T] | Sequence[Model] | Model | None:
        if instance is None:
            return self

        if hasattr(instance, "_loaded_relations") and self.name in instance._loaded_relations:
            return instance._loaded_relations[self.name]

        self._ensure_lazy_allowed(instance, owner, self.name)
        return self._build_query_builder(instance)


class SingleRelation[T: Model](Relation[T]):
    """Base descriptor for to-one Active Record relationships."""

    def _build_query_builder(
        self, instance: Model
    ) -> SingleRelationshipQueryBuilder[T]:
        builder = self.build_lazy_query(instance)
        return SingleRelationshipQueryBuilder(instance, self, builder)

    def query(self, instance: Model) -> SingleRelationshipQueryBuilder[T]:
        """Open a fresh to-one relationship query builder for the given owner model instance."""
        return self._build_query_builder(instance)

    @overload
    def __get__(self, instance: None, owner: type[Model] | None = None) -> Self: ...

    @overload
    def __get__(
        self, instance: Model, owner: type[Model] | None = None
    ) -> SingleRelationshipQueryBuilder[T]: ...

    def __get__(
        self, instance: Model | None, owner: type[Model] | None = None
    ) -> Self | SingleRelationshipQueryBuilder[T] | Sequence[Model] | Model | None:
        if instance is None:
            return self

        if hasattr(instance, "_loaded_relations") and self.name in instance._loaded_relations:
            return instance._loaded_relations[self.name]

        self._ensure_lazy_allowed(instance, owner, self.name)
        return self._build_query_builder(instance)


class HasMany[T: Model](ManyRelation[T]):
    """One-to-many relationship."""

    @overload
    def __init__(
        self,
        related_model: type[T],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self: HasMany[Any],
        related_model: str,
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        related_model: str | type[T],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None:
        super().__init__(related_model, foreign_key=foreign_key, local_key=local_key)

    def chaperone(self, relation_name: str | None = None) -> Self:
        """Automatically hydrate the parent model onto child models loaded from this relation."""
        if relation_name is not None:
            safe_name = validate_identifier(
                relation_name, allow_dotted=False, allow_wildcard=False
            )
            if safe_name.startswith("_"):
                raise ValueError("chaperone() relation_name cannot start with '_'.")
            relation_name = safe_name
        return self._clone(_chaperone=True, _chaperone_relation=relation_name)

    async def eager_load(
        self,
        instances: Sequence[Model],
        *,
        columns: Sequence[str] | None = None,
        constraints: Sequence[Callable[[ModelQueryBuilder[Any]], Any]] = (),
    ) -> None:
        if not instances:
            return

        target_model = self.get_target_model()
        owner_cls = (
            self.owner_cls
            if self.owner_cls is not None
            else instances[0].__class__
        )
        fk = self.foreign_key or f"{snake_case(owner_cls.__name__)}_id"
        local_key = self._resolve_local_key(owner_cls)

        local_keys = [
            getattr(inst, local_key)
            for inst in instances
            if getattr(inst, local_key, None) is not None
        ]
        unique_keys = list(set(local_keys))

        if not unique_keys:
            for inst in instances:
                inst._loaded_relations[self.name] = LoadedList()
            return

        probe = target_model.query()
        self._apply_modifiers(probe)
        probe = _apply_probe_constraints(probe, constraints)

        limit_v = probe.builder._limit_value
        offset_v = probe.builder._offset_value
        has_per_parent_window = len(unique_keys) > 1 and (
            limit_v is not None or offset_v is not None
        )

        select_cols: list[Any] = []
        if columns is not None and probe.builder._columns == ["*"]:
            select_cols = [
                validate_identifier(c, allow_dotted=False, allow_wildcard=False)
                for c in columns
            ]
            if not _has_selected_column(select_cols, target_model.__table__, fk):
                select_cols.append(Column(f"{target_model.__table__}.{fk}", alias="__sp_fk"))
        elif probe.builder._columns != ["*"]:
            select_cols = list(probe.builder._columns)
            if not _has_selected_column(select_cols, target_model.__table__, fk):
                select_cols.append(Column(f"{target_model.__table__}.{fk}", alias="__sp_fk"))

        related_instances: list[Model] = []
        for chunk in _chunk_list(unique_keys):
            q = target_model.query().where(fk, "IN", chunk)
            q._merge_constraints_from(
                probe,
                include_select=False,
                include_limit=not has_per_parent_window,
            )
            if select_cols:
                q.builder._columns = list(select_cols)

            if has_per_parent_window:
                q._eager_loads.clear()
                part_rows = await _fetch_partitioned_rows(
                    q,
                    f"{target_model.__table__}.{fk}",
                    limit_v,
                    offset_v,
                )
                for row in part_rows:
                    related_instances.append(target_model._hydrate(row))
            else:
                rows = await q.get()
                related_instances.extend(rows)

        if has_per_parent_window and probe._eager_loads and related_instances:
            loader = target_model.query()
            loader._eager_loads = {k: v.clone() for k, v in probe._eager_loads.items()}
            await loader._load_relations(related_instances)

        grouped: dict[Any, list[Model]] = {}
        for rel in related_instances:
            if "__sp_fk" in rel.__dict__:
                key = rel.__dict__.pop("__sp_fk")
                rel._extra_attributes.pop("__sp_fk", None)
                rel._init_keys.discard("__sp_fk")
            else:
                key = getattr(rel, fk, None)
            grouped.setdefault(key, []).append(rel)

        inverse_name = (
            self._resolve_chaperone_name(owner_cls, target_model, fk)
            if self._chaperone
            else ""
        )
        for inst in instances:
            key = getattr(inst, local_key, None)
            children = grouped.get(key, [])
            if self._chaperone:
                for child in children:
                    _hydrate_chaperone(inst, child, inverse_name)
            inst._loaded_relations[self.name] = LoadedList(children)

    def build_lazy_query(self, instance: Model) -> ModelQueryBuilder[T]:
        target_model = self._get_target_model_typed()
        owner_cls = (
            self.owner_cls
            if self.owner_cls is not None
            else instance.__class__
        )
        fk = self.foreign_key or f"{snake_case(owner_cls.__name__)}_id"
        local_key = self._resolve_local_key(instance)
        val = getattr(instance, local_key, None)
        builder = target_model.where(fk, val)
        self._apply_modifiers(builder)
        if self._chaperone:
            inverse_name = self._resolve_chaperone_name(owner_cls, target_model, fk)
            builder._chaperone_spec = (instance, inverse_name)
        return builder


class HasOne[T: Model](SingleRelation[T]):
    """One-to-one relationship."""

    @overload
    def __init__(
        self,
        related_model: type[T],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self: HasOne[Any],
        related_model: str,
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        related_model: str | type[T],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None:
        super().__init__(related_model, foreign_key=foreign_key, local_key=local_key)

    def chaperone(self, relation_name: str | None = None) -> Self:
        """Automatically hydrate the parent model onto the child model loaded from this relation."""
        if relation_name is not None:
            safe_name = validate_identifier(
                relation_name, allow_dotted=False, allow_wildcard=False
            )
            if safe_name.startswith("_"):
                raise ValueError("chaperone() relation_name cannot start with '_'.")
            relation_name = safe_name
        return self._clone(_chaperone=True, _chaperone_relation=relation_name)

    async def eager_load(
        self,
        instances: Sequence[Model],
        *,
        columns: Sequence[str] | None = None,
        constraints: Sequence[Callable[[ModelQueryBuilder[Any]], Any]] = (),
    ) -> None:
        if not instances:
            return

        target_model = self.get_target_model()
        owner_cls = (
            self.owner_cls
            if self.owner_cls is not None
            else instances[0].__class__
        )
        fk = self.foreign_key or f"{snake_case(owner_cls.__name__)}_id"
        local_key = self._resolve_local_key(owner_cls)

        local_keys = [
            getattr(inst, local_key)
            for inst in instances
            if getattr(inst, local_key, None) is not None
        ]
        unique_keys = list(set(local_keys))

        if not unique_keys:
            for inst in instances:
                inst._loaded_relations[self.name] = None
            return

        probe = target_model.query()
        self._apply_modifiers(probe)
        probe = _apply_probe_constraints(probe, constraints)

        select_cols: list[Any] = []
        if columns is not None and probe.builder._columns == ["*"]:
            select_cols = [
                validate_identifier(c, allow_dotted=False, allow_wildcard=False)
                for c in columns
            ]
            if not _has_selected_column(select_cols, target_model.__table__, fk):
                select_cols.append(Column(f"{target_model.__table__}.{fk}", alias="__sp_fk"))
        elif probe.builder._columns != ["*"]:
            select_cols = list(probe.builder._columns)
            if not _has_selected_column(select_cols, target_model.__table__, fk):
                select_cols.append(Column(f"{target_model.__table__}.{fk}", alias="__sp_fk"))

        has_per_parent_window = len(unique_keys) > 1
        effective_limit = (
            probe.builder._limit_value if probe.builder._limit_value is not None else 1
        )
        related: list[Model] = []
        for chunk in _chunk_list(unique_keys):
            q = target_model.query().where(fk, "IN", chunk)
            q._merge_constraints_from(
                probe,
                include_select=False,
                include_limit=not has_per_parent_window,
            )
            if select_cols:
                q.builder._columns = list(select_cols)
            if has_per_parent_window:
                q._eager_loads.clear()
                part_rows = await _fetch_partitioned_rows(
                    q,
                    f"{target_model.__table__}.{fk}",
                    effective_limit,
                    probe.builder._offset_value,
                )
                for row in part_rows:
                    related.append(target_model._hydrate(row))
            else:
                if q.builder._limit_value is None:
                    q.limit(1)
                rows = await q.get()
                related.extend(rows)

        if has_per_parent_window and probe._eager_loads and related:
            loader = target_model.query()
            loader._eager_loads = {k: v.clone() for k, v in probe._eager_loads.items()}
            await loader._load_relations(related)

        mapped: dict[Any, Model] = {}
        for r in related:
            if "__sp_fk" in r.__dict__:
                key = r.__dict__.pop("__sp_fk")
                r._extra_attributes.pop("__sp_fk", None)
                r._init_keys.discard("__sp_fk")
            else:
                key = getattr(r, fk, None)
            if key not in mapped:
                mapped[key] = r

        inverse_name = (
            self._resolve_chaperone_name(owner_cls, target_model, fk)
            if self._chaperone
            else ""
        )
        for inst in instances:
            key = getattr(inst, local_key, None)
            child = mapped.get(key, None)
            if child is not None and self._chaperone:
                _hydrate_chaperone(inst, child, inverse_name)
            inst._loaded_relations[self.name] = child

    def build_lazy_query(self, instance: Model) -> ModelQueryBuilder[T]:
        target_model = self._get_target_model_typed()
        owner_cls = (
            self.owner_cls
            if self.owner_cls is not None
            else instance.__class__
        )
        fk = self.foreign_key or f"{snake_case(owner_cls.__name__)}_id"
        local_key = self._resolve_local_key(instance)
        val = getattr(instance, local_key, None)
        builder = target_model.where(fk, val)
        self._apply_modifiers(builder)
        if builder.builder._limit_value is None:
            builder.limit(1)
        if self._chaperone:
            inverse_name = self._resolve_chaperone_name(owner_cls, target_model, fk)
            builder._chaperone_spec = (instance, inverse_name)
        return builder


class BelongsTo[T: Model](SingleRelation[T]):
    """Inverse one-to-one or one-to-many relationship."""

    @overload
    def __init__(
        self,
        related_model: type[T],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self: BelongsTo[Any],
        related_model: str,
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        related_model: str | type[T],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> None:
        super().__init__(related_model, foreign_key=foreign_key, local_key=local_key)

    def _resolve_owner_key(self, target_model: type[Model]) -> str:
        """Resolve referenced primary/owner key on the target parent model."""
        if self.local_key is not None:
            return self.local_key
        return getattr(target_model, "__primary_key__", "id")

    async def eager_load(
        self,
        instances: Sequence[Model],
        *,
        columns: Sequence[str] | None = None,
        constraints: Sequence[Callable[[ModelQueryBuilder[Any]], Any]] = (),
    ) -> None:
        if not instances:
            return

        target_model = self.get_target_model()
        fk = self.foreign_key or f"{snake_case(self.name)}_id"
        owner_key = self._resolve_owner_key(target_model)
        foreign_keys = [
            getattr(inst, fk)
            for inst in instances
            if getattr(inst, fk, None) is not None
        ]
        unique_keys = list(set(foreign_keys))

        if not unique_keys:
            for inst in instances:
                inst._loaded_relations[self.name] = None
            return

        probe = target_model.query()
        self._apply_modifiers(probe, include_limit=False)
        probe = _apply_probe_constraints(probe, constraints)

        select_cols: list[Any] = []
        if columns is not None and probe.builder._columns == ["*"]:
            select_cols = [
                validate_identifier(c, allow_dotted=False, allow_wildcard=False)
                for c in columns
            ]
            if not _has_selected_column(select_cols, target_model.__table__, owner_key):
                select_cols.append(
                    Column(f"{target_model.__table__}.{owner_key}", alias="__sp_fk")
                )
        elif probe.builder._columns != ["*"]:
            select_cols = list(probe.builder._columns)
            if not _has_selected_column(select_cols, target_model.__table__, owner_key):
                select_cols.append(
                    Column(f"{target_model.__table__}.{owner_key}", alias="__sp_fk")
                )

        related_instances: list[Model] = []
        for chunk in _chunk_list(unique_keys):
            q = target_model.query().where(owner_key, "IN", chunk)
            q._merge_constraints_from(probe, include_select=False, include_limit=False)
            if select_cols:
                q.builder._columns = list(select_cols)
            rows = await q.get()
            related_instances.extend(rows)

        mapped: dict[Any, Model] = {}
        for rel in related_instances:
            if "__sp_fk" in rel.__dict__:
                key = rel.__dict__.pop("__sp_fk")
                rel._extra_attributes.pop("__sp_fk", None)
                rel._init_keys.discard("__sp_fk")
            else:
                key = getattr(rel, owner_key, None)
            mapped[key] = rel

        for inst in instances:
            key = getattr(inst, fk, None)
            inst._loaded_relations[self.name] = mapped.get(key, None)

    def build_lazy_query(self, instance: Model) -> ModelQueryBuilder[T]:
        target_model = self._get_target_model_typed()
        fk = self.foreign_key or f"{snake_case(self.name)}_id"
        owner_key = self._resolve_owner_key(target_model)
        val = getattr(instance, fk, None)
        builder = target_model.where(owner_key, val)
        self._apply_modifiers(builder)
        if builder.builder._limit_value is None:
            builder.limit(1)
        return builder


class BelongsToMany[T: Model](ManyRelation[T]):
    """Many-to-many relationship with pivot table."""

    @overload
    def __init__(
        self,
        related_model: type[T],
        pivot_table: str | None = None,
        foreign_pivot_key: str | None = None,
        related_pivot_key: str | None = None,
        parent_key: str | None = None,
        related_key: str | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self: BelongsToMany[Any],
        related_model: str,
        pivot_table: str | None = None,
        foreign_pivot_key: str | None = None,
        related_pivot_key: str | None = None,
        parent_key: str | None = None,
        related_key: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        related_model: str | type[T],
        pivot_table: str | None = None,
        foreign_pivot_key: str | None = None,
        related_pivot_key: str | None = None,
        parent_key: str | None = None,
        related_key: str | None = None,
    ) -> None:
        super().__init__(related_model, local_key=parent_key)
        self.pivot_table = pivot_table
        self.foreign_pivot_key = foreign_pivot_key
        self.related_pivot_key = related_pivot_key
        self.parent_key = parent_key
        self.related_key = related_key
        self._pivot_columns: tuple[str, ...] = ()
        self._pivot_accessor: str = "pivot"
        self._explicit_pivot_accessor: bool = False
        self._with_timestamps: bool = False
        self._pivot_created_at: str = "created_at"
        self._pivot_updated_at: str = "updated_at"

    def with_pivot(self, *columns: str | Sequence[str]) -> Self:
        """Include additional pivot table columns on loaded related models."""
        incoming = _flatten_pivot_columns(columns)
        merged: list[str] = list(self._pivot_columns)
        for col in incoming:
            if col not in merged:
                merged.append(col)
        return self._clone(_pivot_columns=tuple(merged))

    def as_(self, accessor: str) -> Self:
        """Rename the pivot attribute accessor attached to loaded related models."""
        safe_acc = validate_identifier(accessor, allow_dotted=False, allow_wildcard=False)
        if safe_acc.startswith("_"):
            raise ValueError("as_() pivot accessor cannot start with '_'.")
        return self._clone(_pivot_accessor=safe_acc, _explicit_pivot_accessor=True)

    def with_timestamps(
        self,
        created_at: str = "created_at",
        updated_at: str = "updated_at",
    ) -> Self:
        """Populate and select pivot timestamp columns on attach() and retrieval."""
        safe_created = validate_identifier(
            created_at, allow_dotted=False, allow_wildcard=False
        )
        safe_updated = validate_identifier(
            updated_at, allow_dotted=False, allow_wildcard=False
        )
        return self._clone(
            _with_timestamps=True,
            _pivot_created_at=safe_created,
            _pivot_updated_at=safe_updated,
        )

    def order_by_pivot(self, column: str, direction: str = "ASC") -> Self:
        """Order related models by a column on the pivot table."""
        safe_col = validate_identifier(column, allow_dotted=False, allow_wildcard=False)
        upper_dir = direction.upper()
        if upper_dir not in ("ASC", "DESC"):
            raise ValueError("Direction must be ASC or DESC")

        def _apply(q: ModelQueryBuilder[Any], rel: Relation[Any]) -> None:
            if isinstance(rel, BelongsToMany):
                if rel.owner_cls is not None:
                    pt = rel._resolve_pivot_table(rel.owner_cls)
                    q.order_by(f"{pt}.{safe_col}", upper_dir)
                    return
                if rel.pivot_table:
                    q.order_by(f"{rel.pivot_table}.{safe_col}", upper_dir)

        return self._with_modifier(_apply)

    def order_by_pivot_desc(self, column: str) -> Self:
        """Order related models descending by a column on the pivot table."""
        return self.order_by_pivot(column, "DESC")

    def _build_pivot_select_spec(
        self,
        pivot_table: str,
        *,
        fpk: str,
        rpk: str,
    ) -> _PivotHydrationSpec:
        cols: list[str] = [fpk, rpk]
        for col in self._pivot_columns:
            if col not in cols:
                cols.append(col)
        if self._with_timestamps:
            for ts_col in (self._pivot_created_at, self._pivot_updated_at):
                if ts_col not in cols:
                    cols.append(ts_col)
        alias_to_col = tuple((f"__sp_pv_{idx}", col) for idx, col in enumerate(cols))
        return _PivotHydrationSpec(
            pivot_table=pivot_table,
            accessor=self._pivot_accessor,
            alias_to_column=alias_to_col,
            explicit_accessor=self._explicit_pivot_accessor,
        )

    def _resolve_parent_key(self, parent_cls: type[Model]) -> str:
        """Resolve parent key column name using model __primary_key__ unless overridden."""
        if self.parent_key is not None:
            return self.parent_key
        return getattr(parent_cls, "__primary_key__", "id")

    def _resolve_related_key(self, target_cls: type[Model]) -> str:
        """Resolve related key column name using target __primary_key__ unless overridden."""
        if self.related_key is not None:
            return self.related_key
        return getattr(target_cls, "__primary_key__", "id")

    def _resolve_pivot_table(self, parent_cls: type[Model]) -> str:
        if self.pivot_table:
            return self.pivot_table
        names = sorted(
            [snake_case(parent_cls.__name__), snake_case(self.related_model_name)]
        )
        return f"{names[0]}_{names[1]}"

    async def eager_load(
        self,
        instances: Sequence[Model],
        *,
        columns: Sequence[str] | None = None,
        constraints: Sequence[Callable[[ModelQueryBuilder[Any]], Any]] = (),
    ) -> None:
        if not instances:
            return

        target = self.get_target_model()
        parent_cls = (
            self.owner_cls if self.owner_cls is not None else instances[0].__class__
        )
        parent_key = self._resolve_parent_key(parent_cls)
        related_key = self._resolve_related_key(target)
        pivot_table = self._resolve_pivot_table(parent_cls)
        fpk = self.foreign_pivot_key or f"{snake_case(parent_cls.__name__)}_id"
        rpk = self.related_pivot_key or f"{snake_case(target.__name__)}_id"

        parent_keys = [
            getattr(i, parent_key, None)
            for i in instances
            if getattr(i, parent_key, None) is not None
        ]
        unique_keys = list(set(parent_keys))

        if not unique_keys:
            for inst in instances:
                inst._loaded_relations[self.name] = LoadedList()
            return

        pivot_spec = self._build_pivot_select_spec(pivot_table, fpk=fpk, rpk=rpk)
        probe = target.query()
        self._apply_modifiers(probe, owner_cls=parent_cls)
        probe = _apply_probe_constraints(probe, constraints)
        target_fields = target.__fields__
        target_table = target.__table__
        probe.builder._rewrite_column_references(
            lambda col: (
                f"{target_table}.{col}"
                if "." not in col and col in target_fields
                else col
            )
        )

        limit_v = probe.builder._limit_value
        offset_v = probe.builder._offset_value
        has_per_parent_window = len(unique_keys) > 1 and (
            limit_v is not None or offset_v is not None
        )

        if columns is not None and probe.builder._columns == ["*"]:
            base_cols: list[Any] = [
                f"{target.__table__}.{validate_identifier(c, allow_dotted=False, allow_wildcard=False)}"
                for c in columns
            ]
        elif probe.builder._columns != ["*"]:
            base_cols = _qualify_belongs_to_many_columns(
                probe.builder._columns, target.__table__
            )
        else:
            base_cols = [f"{target.__table__}.*"]

        pivot_select_cols = [
            Column(f"{pivot_table}.{col_name}", alias=alias)
            for alias, col_name in pivot_spec.alias_to_column
        ]
        select_cols: list[Any] = [
            *base_cols,
            Column(f"{pivot_table}.{fpk}", alias="_pivot_parent_key"),
            *pivot_select_cols,
        ]

        grouped: dict[Any, list[Model]] = {}
        related_instances: list[Model] = []

        for chunk in _chunk_list(unique_keys):
            q = target.query()
            q.builder.join(
                pivot_table,
                f"{target.__table__}.{related_key}",
                "=",
                f"{pivot_table}.{rpk}",
            )
            q.builder.where(f"{pivot_table}.{fpk}", "IN", chunk)
            q._merge_constraints_from(
                probe,
                include_select=False,
                include_limit=not has_per_parent_window,
            )
            q.builder._columns = list(select_cols)

            if has_per_parent_window:
                q._eager_loads.clear()
                part_rows = await _fetch_partitioned_rows(
                    q,
                    f"{pivot_table}.{fpk}",
                    limit_v,
                    offset_v,
                )
                for row in part_rows:
                    pivot_parent_key = row.pop("_pivot_parent_key")
                    pivot_attrs = _pop_pivot_attrs_from_row(row, pivot_spec)
                    item = target._hydrate(row)
                    _attach_pivot_attrs(
                        item,
                        pivot_spec.accessor,
                        pivot_attrs,
                        explicit_accessor=pivot_spec.explicit_accessor,
                    )
                    grouped.setdefault(pivot_parent_key, []).append(item)
                    related_instances.append(item)
            else:
                q._pivot_spec = pivot_spec
                items = await q.get()
                for item in items:
                    pivot_parent_key = item.__dict__.pop("_pivot_parent_key")
                    item._extra_attributes.pop("_pivot_parent_key", None)
                    item._init_keys.discard("_pivot_parent_key")
                    grouped.setdefault(pivot_parent_key, []).append(item)
                    related_instances.append(item)

        if has_per_parent_window and probe._eager_loads and related_instances:
            loader = target.query()
            loader._eager_loads = {k: v.clone() for k, v in probe._eager_loads.items()}
            await loader._load_relations(related_instances)

        for inst in instances:
            key = getattr(inst, parent_key, None)
            inst._loaded_relations[self.name] = LoadedList(grouped.get(key, []))

    def build_lazy_query(self, instance: Model) -> ModelQueryBuilder[T]:
        target = self._get_target_model_typed()
        parent_cls = (
            self.owner_cls if self.owner_cls is not None else instance.__class__
        )
        parent_key = self._resolve_parent_key(parent_cls)
        related_key = self._resolve_related_key(target)
        pivot_table = self._resolve_pivot_table(parent_cls)
        fpk = self.foreign_pivot_key or f"{snake_case(parent_cls.__name__)}_id"
        rpk = self.related_pivot_key or f"{snake_case(target.__name__)}_id"
        pivot_spec = self._build_pivot_select_spec(pivot_table, fpk=fpk, rpk=rpk)

        builder = target.query()
        # Explicitly scope select to target table so pivot table columns do not overwrite target attributes
        builder.builder.join(
            pivot_table,
            f"{target.__table__}.{related_key}",
            "=",
            f"{pivot_table}.{rpk}",
        )
        builder.builder.where(
            f"{pivot_table}.{fpk}", getattr(instance, parent_key, None)
        )
        self._apply_modifiers(builder, owner_cls=parent_cls)
        if builder.builder._columns == ["*"]:
            builder.select(f"{target.__table__}.*")
        else:
            builder.builder._columns = _qualify_belongs_to_many_columns(
                builder.builder._columns, target.__table__
            )
        for alias, col_name in pivot_spec.alias_to_column:
            builder.builder.add_select(Column(f"{pivot_table}.{col_name}", alias=alias))
        builder._pivot_spec = pivot_spec
        return builder


class _BaseRelationshipQueryBuilder[T: Model]:
    """Shared typed query builder and guard logic for Active Record relationships."""

    def __init__(
        self,
        instance: Model,
        relation: Relation[T],
        builder: ModelQueryBuilder[T],
        *,
        pending_attributes: Mapping[str, Any] | None = None,
    ) -> None:
        self._instance = instance
        self._relation = relation
        self._builder = builder
        self._pending_attributes: dict[str, Any] = (
            dict(pending_attributes)
            if pending_attributes is not None
            else dict(relation._pending_attributes)
        )

    def _not_loaded_error(self, attr: str | None = None) -> RelationNotLoadedError:
        rel_name = self._relation.name
        model_name = self._instance.__class__.__name__
        if attr:
            msg = (
                f"Cannot access attribute '{attr}' because relation '{rel_name}' "
                f"on {model_name} was not eager-loaded. "
                f"Use .with_('{rel_name}') or await the relation query first."
            )
        else:
            msg = (
                f"Relation '{rel_name}' on {model_name} was not eager-loaded. "
                f"Use .with_('{rel_name}') or explicitly query the relationship "
                f"(e.g., 'await {model_name.lower()}.{rel_name}.get()')."
            )
        return RelationNotLoadedError(msg)

    def clone(self) -> Self:
        """Create an independent copy of this scoped relationship query builder."""
        return self.__class__(
            self._instance,
            self._relation,
            self._builder.clone(),
            pending_attributes=self._pending_attributes,
        )

    def chaperone(self, relation_name: str | None = None) -> Self:
        """Automatically hydrate the parent model onto related models returned by this query."""
        if not isinstance(self._relation, (HasMany, HasOne)):
            raise TypeError(
                "chaperone() is only supported on HasMany and HasOne relationships."
            )
        if relation_name is not None:
            safe_name = validate_identifier(
                relation_name, allow_dotted=False, allow_wildcard=False
            )
            if safe_name.startswith("_"):
                raise ValueError("chaperone() relation_name cannot start with '_'.")
            inverse_name = safe_name
        else:
            owner_cls = self._relation.owner_cls or self._instance.__class__
            target_cls = self._relation.get_target_model()
            fk = self._relation.foreign_key or f"{snake_case(owner_cls.__name__)}_id"
            inverse_name = self._relation._resolve_chaperone_name(
                owner_cls, target_cls, fk
            )
        self._builder._chaperone_spec = (self._instance, inverse_name)
        return self

    def with_attributes(
        self,
        attributes: Mapping[str, Any],
        *,
        as_conditions: bool = True,
    ) -> Self:
        """Bind default attributes for creation and (by default) filter this relationship query."""
        if not isinstance(attributes, Mapping):
            raise TypeError(
                f"with_attributes() expects a mapping, got {type(attributes).__name__}."
            )
        if not isinstance(as_conditions, bool):
            raise TypeError("as_conditions must be a bool.")
        for col, val in attributes.items():
            safe_col = validate_identifier(col, allow_dotted=False, allow_wildcard=False)
            self._pending_attributes[safe_col] = val
            if as_conditions:
                self._builder.where(safe_col, val)
        return self

    def to_sql(self, start_idx: int = 1) -> tuple[str, list[Any]]:
        return self._builder.to_sql(start_idx)

    def to_raw_sql(self) -> str:
        return self._builder.to_raw_sql()

    def dump(self) -> Self:
        self._builder.dump()
        return self

    def dump_raw_sql(self) -> Self:
        self._builder.dump_raw_sql()
        return self

    def dd(self) -> NoReturn:
        self._builder.dd()

    def dd_raw_sql(self) -> NoReturn:
        self._builder.dd_raw_sql()

    def allow_all(self) -> Self:
        """Explicitly permit mass UPDATE or DELETE queries without extra filters."""
        self._builder.allow_all()
        return self

    @overload
    def where(
        self,
        column: Callable[[ModelQueryBuilder[T]], Any],
        /,
        *,
        boolean: str = "AND",
    ) -> Self: ...

    @overload
    def where(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self: ...

    def where(
        self,
        column: str | Callable[[ModelQueryBuilder[T]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "where(callback) does not accept operator or value arguments."
                )
            self._builder.where(column, boolean=boolean)
            return self
        if operator_or_value is _MISSING:
            raise TypeError(
                "where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            self._builder.where(column, operator_or_value, boolean=boolean)
        else:
            self._builder.where(column, operator_or_value, value, boolean=boolean)
        return self

    @overload
    def or_where(
        self,
        column: Callable[[ModelQueryBuilder[T]], Any],
        /,
    ) -> Self: ...

    @overload
    def or_where(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
    ) -> Self: ...

    def or_where(
        self,
        column: str | Callable[[ModelQueryBuilder[T]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
    ) -> Self:
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "or_where(callback) does not accept operator or value arguments."
                )
            self._builder.or_where(column)
            return self
        if operator_or_value is _MISSING:
            raise TypeError(
                "or_where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            self._builder.or_where(column, operator_or_value)
        else:
            self._builder.or_where(column, operator_or_value, value)
        return self

    def where_column(
        self, first: str, operator: str, second: str, *, boolean: str = "AND"
    ) -> Self:
        self._builder.where_column(first, operator, second, boolean=boolean)
        return self

    def or_where_column(self, first: str, operator: str, second: str) -> Self:
        self._builder.or_where_column(first, operator, second)
        return self

    def where_exists(
        self,
        query: ModelQueryBuilder[Any] | QueryBuilder,
        *,
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_exists(query, boolean=boolean)
        return self

    def where_not_exists(
        self,
        query: ModelQueryBuilder[Any] | QueryBuilder,
        *,
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_not_exists(query, boolean=boolean)
        return self

    def or_where_exists(self, query: ModelQueryBuilder[Any] | QueryBuilder) -> Self:
        self._builder.or_where_exists(query)
        return self

    def or_where_not_exists(self, query: ModelQueryBuilder[Any] | QueryBuilder) -> Self:
        self._builder.or_where_not_exists(query)
        return self

    def where_any(
        self,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        if value is _MISSING:
            self._builder.where_any(columns, operator_or_value, boolean=boolean)
        else:
            self._builder.where_any(columns, operator_or_value, value, boolean=boolean)
        return self

    def where_all(
        self,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        if value is _MISSING:
            self._builder.where_all(columns, operator_or_value, boolean=boolean)
        else:
            self._builder.where_all(columns, operator_or_value, value, boolean=boolean)
        return self

    def where_none(
        self,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        if value is _MISSING:
            self._builder.where_none(columns, operator_or_value, boolean=boolean)
        else:
            self._builder.where_none(columns, operator_or_value, value, boolean=boolean)
        return self

    def or_where_any(
        self, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> Self:
        if value is _MISSING:
            self._builder.or_where_any(columns, operator_or_value)
        else:
            self._builder.or_where_any(columns, operator_or_value, value)
        return self

    def or_where_all(
        self, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> Self:
        if value is _MISSING:
            self._builder.or_where_all(columns, operator_or_value)
        else:
            self._builder.or_where_all(columns, operator_or_value, value)
        return self

    def or_where_none(
        self, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> Self:
        if value is _MISSING:
            self._builder.or_where_none(columns, operator_or_value)
        else:
            self._builder.or_where_none(columns, operator_or_value, value)
        return self

    def where_past(self, column: str, *, boolean: str = "AND") -> Self:
        self._builder.where_past(column, boolean=boolean)
        return self

    def where_future(self, column: str, *, boolean: str = "AND") -> Self:
        self._builder.where_future(column, boolean=boolean)
        return self

    def or_where_past(self, column: str) -> Self:
        self._builder.or_where_past(column)
        return self

    def or_where_future(self, column: str) -> Self:
        self._builder.or_where_future(column)
        return self

    def where_json_contains(
        self, column: str, value: Any, *, boolean: str = "AND"
    ) -> Self:
        self._builder.where_json_contains(column, value, boolean=boolean)
        return self

    def where_json_doesnt_contain(
        self, column: str, value: Any, *, boolean: str = "AND"
    ) -> Self:
        self._builder.where_json_doesnt_contain(column, value, boolean=boolean)
        return self

    def where_json_contains_key(self, column: str, *, boolean: str = "AND") -> Self:
        self._builder.where_json_contains_key(column, boolean=boolean)
        return self

    def where_json_doesnt_contain_key(
        self, column: str, *, boolean: str = "AND"
    ) -> Self:
        self._builder.where_json_doesnt_contain_key(column, boolean=boolean)
        return self

    def where_json_length(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        if value is _MISSING:
            self._builder.where_json_length(column, operator_or_value, boolean=boolean)
        else:
            self._builder.where_json_length(
                column, operator_or_value, value, boolean=boolean
            )
        return self

    def or_where_json_contains(self, column: str, value: Any) -> Self:
        self._builder.or_where_json_contains(column, value)
        return self

    def or_where_json_doesnt_contain(self, column: str, value: Any) -> Self:
        self._builder.or_where_json_doesnt_contain(column, value)
        return self

    def or_where_json_contains_key(self, column: str) -> Self:
        self._builder.or_where_json_contains_key(column)
        return self

    def or_where_json_doesnt_contain_key(self, column: str) -> Self:
        self._builder.or_where_json_doesnt_contain_key(column)
        return self

    def or_where_json_length(
        self, column: str, operator_or_value: Any, value: Any = _MISSING
    ) -> Self:
        if value is _MISSING:
            self._builder.or_where_json_length(column, operator_or_value)
        else:
            self._builder.or_where_json_length(column, operator_or_value, value)
        return self

    def where_group(
        self,
        callback: Callable[[ModelQueryBuilder[T]], Any],
        *,
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_group(callback, boolean=boolean)
        return self

    def or_where_group(self, callback: Callable[[ModelQueryBuilder[T]], Any]) -> Self:
        self._builder.or_where_group(callback)
        return self

    def where_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> Self:
        self._builder.where_in(column, values)
        return self

    def or_where_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> Self:
        self._builder.or_where_in(column, values)
        return self

    def where_not_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> Self:
        self._builder.where_not_in(column, values)
        return self

    def or_where_not_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> Self:
        self._builder.or_where_not_in(column, values)
        return self

    def where_like(
        self,
        column: str,
        value: str,
        *,
        case_insensitive: bool = False,
        match: str = "contains",
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_like(
            column,
            value,
            case_insensitive=case_insensitive,
            match=match,
            boolean=boolean,
        )
        return self

    def or_where_like(
        self,
        column: str,
        value: str,
        *,
        case_insensitive: bool = False,
        match: str = "contains",
    ) -> Self:
        self._builder.or_where_like(
            column, value, case_insensitive=case_insensitive, match=match
        )
        return self

    def where_ilike(
        self,
        column: str,
        value: str,
        *,
        match: str = "contains",
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_ilike(column, value, match=match, boolean=boolean)
        return self

    def or_where_ilike(
        self,
        column: str,
        value: str,
        *,
        match: str = "contains",
    ) -> Self:
        self._builder.or_where_ilike(column, value, match=match)
        return self

    def where_between(
        self, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> Self:
        self._builder.where_between(column, values, boolean=boolean)
        return self

    def where_not_between(
        self, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> Self:
        self._builder.where_not_between(column, values, boolean=boolean)
        return self

    def or_where_between(self, column: str, values: Sequence[Any]) -> Self:
        self._builder.or_where_between(column, values)
        return self

    def or_where_not_between(self, column: str, values: Sequence[Any]) -> Self:
        self._builder.or_where_not_between(column, values)
        return self

    def where_raw(self, sql: str, bindings: Sequence[Any] | None = None) -> Self:
        self._builder.where_raw(sql, bindings)
        return self

    def or_where_raw(self, sql: str, bindings: Sequence[Any] | None = None) -> Self:
        self._builder.or_where_raw(sql, bindings)
        return self

    def where_null(self, column: str) -> Self:
        self._builder.where_null(column)
        return self

    def or_where_null(self, column: str) -> Self:
        self._builder.or_where_null(column)
        return self

    def where_not_null(self, column: str) -> Self:
        self._builder.where_not_null(column)
        return self

    def or_where_not_null(self, column: str) -> Self:
        self._builder.or_where_not_null(column)
        return self

    def join(
        self,
        table: str,
        first: str,
        operator: str,
        second: str,
        type_: str = "INNER",
    ) -> Self:
        self._builder.join(table, first, operator, second, type_=type_)
        return self

    def left_join(self, table: str, first: str, operator: str, second: str) -> Self:
        self._builder.left_join(table, first, operator, second)
        return self

    def right_join(self, table: str, first: str, operator: str, second: str) -> Self:
        self._builder.right_join(table, first, operator, second)
        return self

    def with_(
        self,
        *relations: str
        | Sequence[str]
        | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> Self:
        self._builder.with_(*relations)
        return self

    def with_count(
        self,
        *relations: str | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> Self:
        self._builder.with_count(*relations)
        return self

    def with_exists(
        self,
        *relations: str | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> Self:
        self._builder.with_exists(*relations)
        return self

    def with_sum(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.with_sum(relation, column, callback)
        return self

    def with_avg(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.with_avg(relation, column, callback)
        return self

    def with_min(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.with_min(relation, column, callback)
        return self

    def with_max(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.with_max(relation, column, callback)
        return self

    def with_where_has(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
    ) -> Self:
        self._builder.with_where_has(relation, callback, operator, count)
        return self

    def order_by(self, column: str, direction: str = "ASC") -> Self:
        self._builder.order_by(column, direction)
        return self

    def order_by_pivot(self, column: str, direction: str = "ASC") -> Self:
        """Order loaded BelongsToMany results by a column on the pivot table."""
        if not isinstance(self._relation, BelongsToMany):
            raise TypeError(
                "order_by_pivot() is only supported on BelongsToMany relationships."
            )
        safe_col = validate_identifier(column, allow_dotted=False, allow_wildcard=False)
        parent_cls = self._relation.owner_cls or self._instance.__class__
        pivot_table = self._relation._resolve_pivot_table(parent_cls)
        self._builder.order_by(f"{pivot_table}.{safe_col}", direction)
        return self

    def order_by_pivot_desc(self, column: str) -> Self:
        """Order loaded BelongsToMany results descending by a column on the pivot table."""
        return self.order_by_pivot(column, "DESC")

    def latest(self, column: str = "created_at") -> Self:
        self._builder.latest(column)
        return self

    def oldest(self, column: str = "created_at") -> Self:
        self._builder.oldest(column)
        return self

    def in_random_order(self) -> Self:
        self._builder.in_random_order()
        return self

    def limit(self, value: int) -> Self:
        self._builder.limit(value)
        return self

    def offset(self, value: int) -> Self:
        self._builder.offset(value)
        return self

    def take(self, value: int) -> Self:
        self._builder.take(value)
        return self

    def skip(self, value: int) -> Self:
        self._builder.skip(value)
        return self

    def group_by(self, *columns: str | Sequence[str]) -> Self:
        self._builder.group_by(*columns)
        return self

    def having(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        boolean: str = "AND",
    ) -> Self:
        self._builder.having(column, operator_or_value, value, boolean=boolean)
        return self

    def or_having(
        self, column: str, operator_or_value: Any, value: Any = _MISSING
    ) -> Self:
        self._builder.or_having(column, operator_or_value, value)
        return self

    def having_raw(
        self,
        sql: str,
        bindings: Sequence[Any] | None = None,
        boolean: str = "AND",
    ) -> Self:
        self._builder.having_raw(sql, bindings, boolean=boolean)
        return self

    def or_having_raw(self, sql: str, bindings: Sequence[Any] | None = None) -> Self:
        self._builder.or_having_raw(sql, bindings)
        return self

    def select(self, *columns: str) -> Self:
        self._builder.select(*columns)
        return self

    def select_raw(self, sql: str, bindings: Sequence[Any] | None = None) -> Self:
        self._builder.select_raw(sql, bindings)
        return self

    def select_count(self, column: str = "*", alias: str | None = None) -> Self:
        self._builder.select_count(column, alias)
        return self

    def select_sum(self, column: str, alias: str | None = None) -> Self:
        self._builder.select_sum(column, alias)
        return self

    def select_avg(self, column: str, alias: str | None = None) -> Self:
        self._builder.select_avg(column, alias)
        return self

    def select_min(self, column: str, alias: str | None = None) -> Self:
        self._builder.select_min(column, alias)
        return self

    def select_max(self, column: str, alias: str | None = None) -> Self:
        self._builder.select_max(column, alias)
        return self

    def distinct(self, *columns: str) -> Self:
        self._builder.distinct(*columns)
        return self

    def shared_lock(self) -> Self:
        self._builder.shared_lock()
        return self

    def lock_for_update(self) -> Self:
        self._builder.lock_for_update()
        return self

    def when(
        self,
        condition: Any,
        callback: Callable[[Self, Any], Any],
        default: Callable[[Self, Any], Any] | None = None,
    ) -> Self:
        """Apply callback if condition is truthy, otherwise apply default callback if provided."""
        if condition:
            res = callback(self, condition)
            return res if isinstance(res, self.__class__) else self
        if default is not None:
            res = default(self, condition)
            return res if isinstance(res, self.__class__) else self
        return self

    def unless(
        self,
        condition: Any,
        callback: Callable[[Self, Any], Any],
        default: Callable[[Self, Any], Any] | None = None,
    ) -> Self:
        """Apply callback if condition is falsy, otherwise apply default callback if provided."""
        return self.when(not condition, callback, default)

    def has(
        self,
        relation: str,
        operator: str = ">=",
        count: int = 1,
        *,
        boolean: str = "AND",
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.has(relation, operator, count, boolean=boolean, callback=callback)
        return self

    def or_has(
        self,
        relation: str,
        operator: str = ">=",
        count: int = 1,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.or_has(relation, operator, count, callback=callback)
        return self

    def doesnt_have(
        self,
        relation: str,
        *,
        boolean: str = "AND",
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.doesnt_have(relation, boolean=boolean, callback=callback)
        return self

    def or_doesnt_have(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.or_doesnt_have(relation, callback=callback)
        return self

    def where_has(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
        *,
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_has(
            relation, callback, operator, count, boolean=boolean
        )
        return self

    def or_where_has(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
    ) -> Self:
        self._builder.or_where_has(relation, callback, operator, count)
        return self

    def where_doesnt_have(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        *,
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_doesnt_have(relation, callback, boolean=boolean)
        return self

    def or_where_doesnt_have(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> Self:
        self._builder.or_where_doesnt_have(relation, callback)
        return self

    def where_attached_to(
        self,
        model_or_models: Model | Sequence[Model],
        relation: str | None = None,
        *,
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_attached_to(model_or_models, relation, boolean=boolean)
        return self

    def or_where_attached_to(
        self,
        model_or_models: Model | Sequence[Model],
        relation: str | None = None,
    ) -> Self:
        self._builder.or_where_attached_to(model_or_models, relation)
        return self

    def where_relation(
        self,
        relation: str,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> Self:
        self._builder.where_relation(
            relation, column, operator_or_value, value, boolean=boolean
        )
        return self

    def or_where_relation(
        self,
        relation: str,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
    ) -> Self:
        self._builder.or_where_relation(relation, column, operator_or_value, value)
        return self

    async def get(self) -> ModelCollection[T]:
        """Execute the relationship query and return hydrated models."""
        return await self._builder.get()

    async def first(self) -> T | None:
        """Fetch the first record matching the relationship scope."""
        return await self._builder.first()

    async def first_or_fail(self) -> T:
        """Fetch the first related record or raise ModelNotFoundError."""
        return await self._builder.first_or_fail()

    async def count(self, column: str = "*") -> int:
        """Return the count of related records."""
        return await self._builder.count(column)

    async def exists(self) -> bool:
        """Return True if at least one related record exists."""
        return await self._builder.exists()

    async def sum(self, column: str) -> Any:
        return await self._builder.sum(column)

    async def min(self, column: str) -> Any:
        return await self._builder.min(column)

    async def max(self, column: str) -> Any:
        return await self._builder.max(column)

    async def avg(self, column: str) -> Any:
        return await self._builder.avg(column)

    async def value(self, column: str) -> Any | None:
        return await self._builder.value(column)

    @overload
    async def pluck(self, column: str, key: None = None) -> list[Any]: ...

    @overload
    async def pluck(self, column: str, key: str) -> dict[Any, Any]: ...

    async def pluck(
        self, column: str, key: str | None = None
    ) -> list[Any] | dict[Any, Any]:
        if key is None:
            return await self._builder.pluck(column)
        return await self._builder.pluck(column, key)

    async def increment(
        self, column: str, amount: float = 1, extra: Mapping[str, Any] | None = None
    ) -> str:
        return await self._builder.increment(column, amount, extra=extra)

    async def decrement(
        self, column: str, amount: float = 1, extra: Mapping[str, Any] | None = None
    ) -> str:
        return await self._builder.decrement(column, amount, extra=extra)

    async def chunk(
        self,
        count: int,
        callback: Callable[[list[T]], Awaitable[bool | None] | bool | None],
    ) -> bool:
        return await self._builder.chunk(count, callback)

    async def chunk_by_id(
        self,
        count: int,
        callback: Callable[[list[T]], Awaitable[bool | None] | bool | None],
        column: str | None = None,
    ) -> bool:
        return await self._builder.chunk_by_id(count, callback, column=column)

    async def upsert(
        self,
        values: Sequence[Mapping[str, Any]],
        unique_by: Sequence[str] | str,
        update_columns: Sequence[str] | None = None,
    ) -> int:
        return await self._builder.upsert(values, unique_by, update_columns=update_columns)

    async def paginate(
        self, per_page: int = 15, page: int = 1
    ) -> Paginator[T]:
        return await self._builder.paginate(per_page=per_page, page=page)

    async def simple_paginate(
        self, per_page: int = 15, page: int = 1
    ) -> SimplePaginator[T]:
        return await self._builder.simple_paginate(per_page=per_page, page=page)

    async def update(self, data: Mapping[str, Any] | BaseSchema) -> str:
        return await self._builder.update(data)

    async def delete(self) -> str:
        return await self._builder.delete()

    async def attach(self, model_or_id: Any, **pivot_extra: Any) -> None:
        """Attach a related model to this parent model in the pivot table."""
        if not isinstance(self._relation, BelongsToMany):
            raise TypeError("attach() is only supported on BelongsToMany relationships.")
        target_model = self._relation.get_target_model()
        target_id = (
            model_or_id.get_primary_key()
            if hasattr(model_or_id, "get_primary_key")
            else model_or_id
        )
        parent_cls = self._relation.owner_cls or self._instance.__class__
        parent_key = self._relation._resolve_parent_key(parent_cls)
        parent_id = getattr(self._instance, parent_key, None)
        if parent_id is None:
            raise QueryError("Cannot attach relation on an unsaved model without a primary key.")
        if target_id is None:
            raise QueryError("Cannot attach a related model without a primary key.")
        pivot_table = self._relation._resolve_pivot_table(parent_cls)
        fpk = self._relation.foreign_pivot_key or f"{snake_case(parent_cls.__name__)}_id"
        rpk = self._relation.related_pivot_key or f"{snake_case(target_model.__name__)}_id"

        data: dict[str, Any] = {fpk: parent_id, rpk: target_id, **pivot_extra}
        if self._relation._with_timestamps:
            now = datetime.now(UTC)
            data.setdefault(self._relation._pivot_created_at, now)
            data.setdefault(self._relation._pivot_updated_at, now)
        await Query.table(pivot_table).insert(data)

    async def detach(self, model_or_id: Any = None) -> int:
        """Detach related model(s) from this parent model in the pivot table."""
        if not isinstance(self._relation, BelongsToMany):
            raise TypeError("detach() is only supported on BelongsToMany relationships.")
        target_model = self._relation.get_target_model()
        parent_cls = self._relation.owner_cls or self._instance.__class__
        parent_key = self._relation._resolve_parent_key(parent_cls)
        parent_id = getattr(self._instance, parent_key, None)
        if parent_id is None:
            raise QueryError("Cannot detach relation on an unsaved model without a primary key.")
        pivot_table = self._relation._resolve_pivot_table(parent_cls)
        fpk = self._relation.foreign_pivot_key or f"{snake_case(parent_cls.__name__)}_id"
        rpk = self._relation.related_pivot_key or f"{snake_case(target_model.__name__)}_id"

        q = Query.table(pivot_table).where(fpk, parent_id)
        if model_or_id is not None:
            target_id = (
                model_or_id.get_primary_key()
                if hasattr(model_or_id, "get_primary_key")
                else model_or_id
            )
            if target_id is None:
                raise QueryError("Cannot detach a related model without a primary key.")
            q = q.where(rpk, target_id)
        res = await q.delete()
        if isinstance(res, str) and res.startswith("DELETE"):
            try:
                return int(res.split()[-1])
            except ValueError:
                return 1
        return 1 if res else 0

    async def sync(self, ids_or_models: Sequence[Any]) -> None:
        """Sync pivot table connections to match the provided list of models or ids."""
        if not isinstance(self._relation, BelongsToMany):
            raise TypeError("sync() is only supported on BelongsToMany relationships.")
        target_model = self._relation.get_target_model()
        parent_cls = self._relation.owner_cls or self._instance.__class__
        parent_key = self._relation._resolve_parent_key(parent_cls)
        parent_id = getattr(self._instance, parent_key, None)
        if parent_id is None:
            raise QueryError(
                "Cannot sync relation on an unsaved model without a primary key."
            )
        pivot_table = self._relation._resolve_pivot_table(parent_cls)
        fpk = self._relation.foreign_pivot_key or f"{snake_case(parent_cls.__name__)}_id"
        rpk = self._relation.related_pivot_key or f"{snake_case(target_model.__name__)}_id"

        target_ids: list[Any] = []
        for item in ids_or_models:
            target_id = (
                item.get_primary_key()
                if hasattr(item, "get_primary_key")
                else item
            )
            if target_id is None:
                raise QueryError("Cannot attach a related model without a primary key.")
            target_ids.append(target_id)

        now = datetime.now(UTC) if self._relation._with_timestamps else None
        rows: list[dict[str, Any]] = []
        for target_id in target_ids:
            row: dict[str, Any] = {fpk: parent_id, rpk: target_id}
            if now is not None:
                row[self._relation._pivot_created_at] = now
                row[self._relation._pivot_updated_at] = now
            rows.append(row)

        async with db.transaction():
            await self.detach()
            if rows:
                await Query.table(pivot_table)._insert_batch(rows)

    def _require_parent_key(self) -> tuple[str, Any]:
        if isinstance(self._relation, BelongsToMany):
            parent_cls = self._relation.owner_cls or self._instance.__class__
            key_name = self._relation._resolve_parent_key(parent_cls)
        else:
            key_name = self._relation._resolve_local_key(self._instance)
        parent_val = getattr(self._instance, key_name, None)
        if parent_val is None:
            raise QueryError(
                f"Cannot persist related model on an unsaved "
                f"{self._instance.__class__.__name__} without primary key '{key_name}'."
            )
        return key_name, parent_val

    def _has_relation_fk_name(self) -> str:
        owner_name = (
            self._relation.owner_cls.__name__
            if self._relation.owner_cls is not None
            else self._instance.__class__.__name__
        )
        return self._relation.foreign_key or f"{snake_case(owner_name)}_id"

    async def save(self, model: T, **pivot_attributes: Any) -> T:
        """Persist a related model instance and associate it with the parent model."""
        target_cls = self._builder.model_cls
        if not isinstance(model, target_cls):
            raise TypeError(
                f"save() expects an instance of {target_cls.__name__}, "
                f"got {type(model).__name__}."
            )

        if isinstance(self._relation, (HasMany, HasOne)):
            if pivot_attributes:
                raise TypeError(
                    "Pivot attributes are only supported when saving on a BelongsToMany relationship."
                )
            _, parent_val = self._require_parent_key()
            fk = self._has_relation_fk_name()
            trusted: dict[str, Any] = {}
            for k, v in self._pending_attributes.items():
                if k not in model._init_keys and k not in model._modified_keys:
                    trusted[k] = copy.deepcopy(v)
            trusted[fk] = parent_val
            model.force_fill(**trusted)
            await model.save()
            if self._builder._chaperone_spec is not None:
                _hydrate_chaperone(
                    self._instance, model, self._builder._chaperone_spec[1]
                )
            return model

        if isinstance(self._relation, BelongsToMany):
            self._require_parent_key()
            trusted_b2m: dict[str, Any] = {}
            for k, v in self._pending_attributes.items():
                if k not in model._init_keys and k not in model._modified_keys:
                    trusted_b2m[k] = copy.deepcopy(v)
            if trusted_b2m:
                model.force_fill(**trusted_b2m)
            async with db.transaction():
                if not model._exists or model.is_dirty():
                    await model.save()
                await self.attach(model, **pivot_attributes)
            return model

        raise TypeError("save() is not supported on BelongsTo relationships.")

    async def save_many(self, models: Iterable[T]) -> ModelCollection[T]:
        """Persist and associate multiple related model instances inside a transaction."""
        if not isinstance(self._relation, (HasMany, BelongsToMany)):
            raise TypeError(
                "save_many() is only supported on HasMany and BelongsToMany relationships."
            )
        if (
            isinstance(models, (str, bytes, bytearray, memoryview, Mapping))
            or hasattr(models, "get_primary_key")
            or not isinstance(models, Iterable)
        ):
            raise TypeError(
                f"save_many() expects an iterable of {self._builder.model_cls.__name__} instances, "
                f"got {type(models).__name__}."
            )

        model_list = list(models)
        if not model_list:
            return ModelCollection()

        target_cls = self._builder.model_cls
        for item in model_list:
            if not isinstance(item, target_cls):
                raise TypeError(
                    f"save_many() items must be {target_cls.__name__} instances, "
                    f"got {type(item).__name__}."
                )

        self._require_parent_key()
        saved: ModelCollection[T] = ModelCollection()
        async with db.transaction():
            for item in model_list:
                saved.append(await self.save(item))
        return saved

    async def create(
        self, *args: Mapping[str, Any] | BaseSchema, **kwargs: Any
    ) -> T:
        """Create a new model instance pre-bound to this relationship."""
        if isinstance(self._relation, BelongsToMany):
            raise NotImplementedError(
                "create() would leave the new row unlinked; use attach()."
            )
        if isinstance(self._relation, BelongsTo):
            raise TypeError("create() is not supported on BelongsTo relationships.")

        target_cls = self._builder.model_cls
        caller_data = target_cls._extract_create_mapping(args, kwargs)
        explicit_keys = target_cls._extract_explicit_create_keys(args, kwargs)
        _, parent_val = self._require_parent_key()
        fk = self._has_relation_fk_name()

        instance = target_cls()
        instance.fill(**caller_data)
        trusted: dict[str, Any] = {
            k: copy.deepcopy(v)
            for k, v in self._pending_attributes.items()
            if k not in explicit_keys
        }
        trusted[fk] = parent_val
        instance.force_fill(**trusted)
        await instance.save()

        if self._builder._chaperone_spec is not None:
            _hydrate_chaperone(
                self._instance, instance, self._builder._chaperone_spec[1]
            )
        return instance

    async def create_many(
        self, records: Iterable[Mapping[str, Any] | BaseSchema]
    ) -> ModelCollection[T]:
        """Create and persist multiple related models inside a transaction."""
        if isinstance(self._relation, BelongsToMany):
            raise NotImplementedError(
                "create_many() would leave the new rows unlinked; use attach()."
            )
        if not isinstance(self._relation, HasMany):
            raise TypeError(
                "create_many() is only supported on HasMany relationships."
            )
        if (
            isinstance(records, (str, bytes, bytearray, memoryview, Mapping))
            or getattr(type(records), "_is_swiftpy_schema", False) is True
            or not isinstance(records, Iterable)
        ):
            raise TypeError(
                f"create_many() expects an iterable of mappings or BaseSchema instances, "
                f"got {type(records).__name__}."
            )

        record_list = list(records)
        if not record_list:
            return ModelCollection()

        self._require_parent_key()
        created: ModelCollection[T] = ModelCollection()
        async with db.transaction():
            for rec in record_list:
                created.append(await self.create(rec))
        return created

    def __iter__(self) -> Iterator[T]:
        raise self._not_loaded_error()

    def __len__(self) -> int:
        raise self._not_loaded_error()

    def __bool__(self) -> bool:
        raise self._not_loaded_error()

    @overload
    def __getitem__(self, key: int) -> T: ...

    @overload
    def __getitem__(self, key: slice) -> ModelCollection[T]: ...

    def __getitem__(self, key: int | slice) -> T | ModelCollection[T]:
        raise self._not_loaded_error()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(
                f"'{self.__class__.__name__}' object has no attribute '{name}'"
            )
        if hasattr(self._builder, name):
            attr = getattr(self._builder, name)
            if callable(attr):
                def _delegated(*args: Any, **kwargs: Any) -> Any:
                    res = attr(*args, **kwargs)
                    return self if res is self._builder else res

                return _delegated
            return attr
        raise self._not_loaded_error(name)


class RelationshipQueryBuilder[T: Model](_BaseRelationshipQueryBuilder[T]):
    """Scoped query builder for an Active Record relationship.

    Lazily awaitable when explicitly queried (e.g. `await user.posts` or
    `await user.posts.where("published", True).get()`).

    Synchronous data access (such as iterating, `len()`, or accessing model attributes)
    raises `RelationNotLoadedError` to prevent silent N+1 query antipatterns.
    """

    def __await__(self) -> Generator[Any, None, ModelCollection[T]]:
        """Allow directly awaiting the relation query builder."""
        return self.get().__await__()


class SingleRelationshipQueryBuilder[T: Model](_BaseRelationshipQueryBuilder[T]):
    """Scoped query builder for singular Active Record relationships (HasOne / BelongsTo)."""

    def __await__(self) -> Generator[Any, None, T | None]:
        """Allow directly awaiting the single-record relationship query builder."""
        return self.first().__await__()


class RelationDescriptor[TRel: Relation[Any]]:
    """Descriptor that intercepts relation property access on Model instances."""

    def __init__(self, name: str, relation: TRel) -> None:
        self.name = name
        self._relation: TRel = relation

    @property
    def relation(self) -> TRel:
        """Return the underlying Relation configuration object."""
        return self._relation

    @overload
    def __get__(self, instance: None, owner: type[Model] | None = None) -> TRel: ...

    @overload
    def __get__[T: Model](
        self: RelationDescriptor[SingleRelation[T]],
        instance: Model,
        owner: type[Model] | None = None,
    ) -> SingleRelationshipQueryBuilder[T]: ...

    @overload
    def __get__[T: Model](
        self: RelationDescriptor[ManyRelation[T]],
        instance: Model,
        owner: type[Model] | None = None,
    ) -> RelationshipQueryBuilder[T]: ...

    @overload
    def __get__(
        self, instance: Model, owner: type[Model] | None = None
    ) -> RelationshipQueryBuilder[Any]: ...

    def __get__(
        self, instance: Model | None, owner: type[Model] | None = None
    ) -> TRel | _BaseRelationshipQueryBuilder[Any] | Sequence[Model] | Model | None:
        if instance is None:
            return self._relation

        if hasattr(instance, "_loaded_relations") and self.name in instance._loaded_relations:
            return instance._loaded_relations[self.name]

        Relation._ensure_lazy_allowed(instance, owner, self.name)
        return self._relation._build_query_builder(instance)

    def __set__(self, instance: Model, value: Any) -> None:
        instance._loaded_relations[self.name] = value


__all__ = [
    "BelongsTo",
    "BelongsToMany",
    "HasMany",
    "HasOne",
    "LazyLoadingDisabledError",
    "LoadedList",
    "ManyRelation",
    "Pivot",
    "Relation",
    "RelationDescriptor",
    "RelationNotLoadedError",
    "RelationshipQueryBuilder",
    "SingleRelation",
    "SingleRelationshipQueryBuilder",
]
