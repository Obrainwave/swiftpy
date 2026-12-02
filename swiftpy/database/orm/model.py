from __future__ import annotations

import copy
import importlib
import inspect
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    NoReturn,
    Self,
    TypeGuard,
    TypeVar,
    get_origin,
    get_type_hints,
    overload,
)

from swiftpy.database.exceptions import ModelNotFoundError
from swiftpy.database.identifiers import quote_identifier, validate_identifier
from swiftpy.database.orm.collection import ModelCollection
from swiftpy.database.orm.fields import Field, FieldInfo, VectorFieldInfo
from swiftpy.database.orm.registry import (
    _MODEL_REGISTRY,
    restore_model_registry,
    snapshot_model_registry,
)
from swiftpy.database.orm.relationships import (
    BelongsTo,
    BelongsToMany,
    HasMany,
    HasOne,
    Pivot,
    Relation,
    RelationDescriptor,
    RelationshipQueryBuilder,
    SingleRelationshipQueryBuilder,
    _attach_pivot_attrs,
    _hydrate_chaperone,
    _PivotHydrationSpec,
    _pop_pivot_attrs_from_row,
)
from swiftpy.database.pagination import Paginator, SimplePaginator
from swiftpy.database.query_builder import (
    Query,
    QueryBuilder,
    QueryError,
    Raw,
    _SelectSubquery,
)
from swiftpy.database.transaction import get_active_connection
from swiftpy.events.dispatcher import EventDispatcher
from swiftpy.support.strings import pluralize, snake_case

if TYPE_CHECKING:
    from swiftpy.database.factories import (
        Factory,
        FactoryBatch,
    )
    from swiftpy.database.factories import (
        Sequence as FactorySequence,
    )
    from swiftpy.schemas.base import BaseSchema

T = TypeVar("T", bound="Model")
_TRelModel = TypeVar("_TRelModel", bound="Model")
_MISSING = object()
_factory_resolver: Callable[[type[Any]], Factory[Any]] | None = None


def _is_schema_instance(value: Any) -> TypeGuard[BaseSchema]:
    return getattr(type(value), "_is_swiftpy_schema", False) is True


def _set_factory_resolver(
    resolver: Callable[[type[Any]], Factory[Any]],
) -> None:
    """Register the model factory resolver once `swiftpy.database.factories` loads."""
    global _factory_resolver
    _factory_resolver = resolver


class _UnsetType:
    """Sentinel type for omitted optional update payloads."""


_UNSET = _UnsetType()
logger = logging.getLogger(__name__)


class PrimaryKeyError(RuntimeError, ValueError):
    """Raised when a primary key is invalid, composite, or missing on a persisted model."""


class MassAssignmentError(ValueError):
    """Raised when an attribute cannot be mass-assigned."""


def _unwrap_builder_value(value: Any) -> Any:
    """Extract the underlying QueryBuilder when a ModelQueryBuilder subquery is supplied."""
    return value.builder if isinstance(value, ModelQueryBuilder) else value


def _make_intermediate_where_has_constraint(
    tail: str,
    callback: Callable[[ModelQueryBuilder[Any]], Any] | None,
    operator: str,
    count: int,
) -> Callable[[ModelQueryBuilder[Any]], ModelQueryBuilder[Any]]:
    def _constraint(q: ModelQueryBuilder[Any]) -> ModelQueryBuilder[Any]:
        return q.where_has(tail, callback, operator, count)

    return _constraint


@dataclass(frozen=True, slots=True)
class _RelationAggregateSpec:
    relation: str
    fn: str
    column: str | None
    alias: str
    callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None


@dataclass
class _EagerLoadNode:
    columns: tuple[str, ...] | None = None
    constraints: list[Callable[[ModelQueryBuilder[Any]], Any]] = field(
        default_factory=list
    )
    children: dict[str, _EagerLoadNode] = field(default_factory=dict)

    def clone(self) -> _EagerLoadNode:
        return _EagerLoadNode(
            columns=self.columns,
            constraints=list(self.constraints),
            children={k: v.clone() for k, v in self.children.items()},
        )


def _merge_eager_load_tree(
    target: dict[str, _EagerLoadNode],
    source: Mapping[str, _EagerLoadNode],
) -> None:
    for name, src_node in source.items():
        if name not in target:
            target[name] = src_node.clone()
            continue
        dst_node = target[name]
        if src_node.columns is not None:
            if dst_node.columns is None:
                dst_node.columns = src_node.columns
            else:
                dst_node.columns = tuple(
                    dict.fromkeys([*dst_node.columns, *src_node.columns])
                )
        dst_node.constraints.extend(src_node.constraints)
        if src_node.children:
            _merge_eager_load_tree(dst_node.children, src_node.children)


def _parse_eager_load_segment(segment: str) -> tuple[str, tuple[str, ...] | None]:
    clean = segment.strip()
    if not clean:
        raise ValueError("Eager-load relation path cannot contain empty segments.")
    if ":" not in clean:
        return clean, None
    rel_name, raw_cols = clean.split(":", 1)
    rel_clean = rel_name.strip()
    if not rel_clean:
        raise ValueError(f"Missing relation name in eager-load spec {segment!r}.")
    raw_col_parts = [c.strip() for c in raw_cols.split(",")]
    if not raw_cols.strip() or any(not c for c in raw_col_parts):
        raise ValueError(
            f"Invalid column list in eager-load spec {segment!r}; expected 'relation:col1,col2'."
        )
    cols = tuple(
        validate_identifier(c, allow_dotted=False, allow_wildcard=False)
        for c in raw_col_parts
    )
    return rel_clean, cols


def _parse_relation_alias(raw: str, default_suffix: str) -> tuple[str, str]:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Relation specification must be a non-empty string.")
    parts = re.split(r"\s+as\s+", raw.strip(), maxsplit=1, flags=re.IGNORECASE)
    rel_name = parts[0].strip()
    if not rel_name or "." in rel_name:
        raise ValueError(
            f"Relation '{raw}' must reference a single direct relationship name."
        )
    if len(parts) == 2:
        alias_raw = parts[1].strip()
        if not alias_raw:
            raise ValueError(f"Empty alias in relation specification {raw!r}.")
        alias = validate_identifier(alias_raw, allow_dotted=False, allow_wildcard=False)
    else:
        alias = validate_identifier(
            f"{snake_case(rel_name)}_{default_suffix}",
            allow_dotted=False,
            allow_wildcard=False,
        )
    return rel_name, alias


def _validate_sync_callback(
    callback: Callable[[ModelQueryBuilder[Any]], Any], *, context: str
) -> Callable[[ModelQueryBuilder[Any]], Any]:
    if not callable(callback):
        raise TypeError(f"{context} callback must be callable.")
    if inspect.iscoroutinefunction(callback):
        raise TypeError(f"{context} callback must be synchronous.")
    return callback


class ModelQueryBuilder[T: Model]:
    """Hydrates database records into strongly typed Active Record Model instances."""

    def __init__(self, model_cls: type[T]) -> None:
        self.model_cls = model_cls
        self.builder = Query.table(model_cls.__table__)
        self._eager_loads: dict[str, _EagerLoadNode] = {}
        self._with_aggregates: list[_RelationAggregateSpec] = []
        self._chaperone_spec: tuple[Model, str] | None = None
        self._pivot_spec: _PivotHydrationSpec | None = None

    def clone(self) -> ModelQueryBuilder[T]:
        """Create an independent copy of this ModelQueryBuilder."""
        cloned = self.__class__(self.model_cls)
        cloned.builder = self.builder.clone()
        cloned._eager_loads = {k: v.clone() for k, v in self._eager_loads.items()}
        cloned._with_aggregates = list(self._with_aggregates)
        cloned._chaperone_spec = self._chaperone_spec
        cloned._pivot_spec = self._pivot_spec
        return cloned

    def _merge_constraints_from(
        self,
        probe: ModelQueryBuilder[Any],
        *,
        include_select: bool = True,
        include_order: bool = True,
        include_limit: bool = True,
    ) -> None:
        """Merge query clauses from a probe ModelQueryBuilder safely (grouping WHERE clauses)."""
        self.builder._merge_where_group_from(probe.builder, boolean="AND")
        self.builder._joins.extend(probe.builder._joins)
        for grp in probe.builder._groups:
            if grp not in self.builder._groups:
                self.builder._groups.append(grp)
        self.builder._havings.extend(probe.builder._havings)
        self.builder._raw_havings.extend(
            (b, Raw(rh.sql, list(rh.bindings))) for b, rh in probe.builder._raw_havings
        )
        self.builder._select_aliases.update(probe.builder._select_aliases)
        if probe.builder._distinct:
            self.builder._distinct = True
            self.builder._distinct_columns = list(probe.builder._distinct_columns)
        if include_select and probe.builder._columns != ["*"]:
            self.builder._columns = [
                Raw(col.sql, list(col.bindings))
                if isinstance(col, Raw)
                else (
                    _SelectSubquery(col.query.clone(), col.alias, col.exists_mode)
                    if isinstance(col, _SelectSubquery)
                    else col
                )
                for col in probe.builder._columns
            ]
        if include_order:
            if probe.builder._order_random:
                self.builder._order_random = True
                self.builder._order_column = None
                self.builder._order_name = None
            elif probe.builder._order_column is not None:
                self.builder._order_random = False
                self.builder._order_column = probe.builder._order_column
                self.builder._order_name = probe.builder._order_name
                self.builder._order_direction = probe.builder._order_direction
        if include_limit:
            if probe.builder._limit_value is not None:
                self.builder._limit_value = probe.builder._limit_value
            if probe.builder._offset_value is not None:
                self.builder._offset_value = probe.builder._offset_value
        _merge_eager_load_tree(self._eager_loads, probe._eager_loads)
        for spec in probe._with_aggregates:
            self._add_aggregate_spec(spec)

    def _qualified_builder(self) -> QueryBuilder:
        if self._pivot_spec is None:
            return self.builder
        qualified = self.builder.clone()
        target_table = self.model_cls.__table__
        target_fields = self.model_cls.__fields__
        qualified._rewrite_column_references(
            lambda col: (
                f"{target_table}.{col}"
                if "." not in col and col in target_fields
                else col
            )
        )
        return qualified

    def _qualify_column_if_pivoted(self, column: str) -> str:
        if (
            self._pivot_spec is not None
            and "." not in column
            and column in self.model_cls.__fields__
        ):
            return f"{self.model_cls.__table__}.{column}"
        return column

    def _compiled_builder(self) -> QueryBuilder:
        base = self._qualified_builder()
        if not self._with_aggregates:
            return base
        compiled = base.clone() if base is self.builder else base
        for idx, spec in enumerate(self._with_aggregates):
            compiled.add_select(self._compile_aggregate_subquery(spec, idx))
        return compiled

    def to_sql(self, start_idx: int = 1) -> tuple[str, list[Any]]:
        return self._compiled_builder().to_sql(start_idx)

    def to_raw_sql(self) -> str:
        return self._compiled_builder().to_raw_sql()

    def dump(self) -> ModelQueryBuilder[T]:
        self._compiled_builder().dump()
        return self

    def dump_raw_sql(self) -> ModelQueryBuilder[T]:
        self._compiled_builder().dump_raw_sql()
        return self

    def dd(self) -> NoReturn:
        self._compiled_builder().dd()

    def dd_raw_sql(self) -> NoReturn:
        self._compiled_builder().dd_raw_sql()

    def allow_all(self) -> ModelQueryBuilder[T]:
        """Explicitly permit mass UPDATE or DELETE queries without a WHERE clause (Decision D-10)."""
        self.builder.allow_all()
        return self

    @overload
    def where(
        self,
        column: Callable[[ModelQueryBuilder[T]], Any],
        /,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]: ...

    @overload
    def where(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]: ...

    def where(
        self,
        column: str | Callable[[ModelQueryBuilder[T]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "where(callback) does not accept operator or value arguments."
                )
            return self.where_group(column, boolean=boolean)
        if operator_or_value is _MISSING:
            raise TypeError(
                "where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            self.builder.where(
                column, _unwrap_builder_value(operator_or_value), boolean=boolean
            )
        else:
            self.builder.where(
                column,
                operator_or_value,
                _unwrap_builder_value(value),
                boolean=boolean,
            )
        return self

    @overload
    def or_where(
        self,
        column: Callable[[ModelQueryBuilder[T]], Any],
        /,
    ) -> ModelQueryBuilder[T]: ...

    @overload
    def or_where(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
    ) -> ModelQueryBuilder[T]: ...

    def or_where(
        self,
        column: str | Callable[[ModelQueryBuilder[T]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
    ) -> ModelQueryBuilder[T]:
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "or_where(callback) does not accept operator or value arguments."
                )
            return self.where_group(column, boolean="OR")
        if operator_or_value is _MISSING:
            raise TypeError(
                "or_where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            self.builder.or_where(column, _unwrap_builder_value(operator_or_value))
        else:
            self.builder.or_where(
                column, operator_or_value, _unwrap_builder_value(value)
            )
        return self

    def where_column(
        self, first: str, operator: str, second: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[T]:
        self.builder.where_column(first, operator, second, boolean=boolean)
        return self

    def or_where_column(
        self, first: str, operator: str, second: str
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_column(first, operator, second)
        return self

    def where_exists(
        self,
        query: ModelQueryBuilder[Any] | QueryBuilder,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        self.builder.where_exists(
            query.builder if isinstance(query, ModelQueryBuilder) else query,
            boolean=boolean,
        )
        return self

    def where_not_exists(
        self,
        query: ModelQueryBuilder[Any] | QueryBuilder,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        self.builder.where_not_exists(
            query.builder if isinstance(query, ModelQueryBuilder) else query,
            boolean=boolean,
        )
        return self

    def or_where_exists(
        self, query: ModelQueryBuilder[Any] | QueryBuilder
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_exists(
            query.builder if isinstance(query, ModelQueryBuilder) else query
        )
        return self

    def or_where_not_exists(
        self, query: ModelQueryBuilder[Any] | QueryBuilder
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_not_exists(
            query.builder if isinstance(query, ModelQueryBuilder) else query
        )
        return self

    def where_any(
        self,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.where_any(columns, operator_or_value, boolean=boolean)
        else:
            self.builder.where_any(
                columns, operator_or_value, value, boolean=boolean
            )
        return self

    def where_all(
        self,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.where_all(columns, operator_or_value, boolean=boolean)
        else:
            self.builder.where_all(
                columns, operator_or_value, value, boolean=boolean
            )
        return self

    def where_none(
        self,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.where_none(columns, operator_or_value, boolean=boolean)
        else:
            self.builder.where_none(
                columns, operator_or_value, value, boolean=boolean
            )
        return self

    def or_where_any(
        self, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.or_where_any(columns, operator_or_value)
        else:
            self.builder.or_where_any(columns, operator_or_value, value)
        return self

    def or_where_all(
        self, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.or_where_all(columns, operator_or_value)
        else:
            self.builder.or_where_all(columns, operator_or_value, value)
        return self

    def or_where_none(
        self, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.or_where_none(columns, operator_or_value)
        else:
            self.builder.or_where_none(columns, operator_or_value, value)
        return self

    def where_past(self, column: str, *, boolean: str = "AND") -> ModelQueryBuilder[T]:
        self.builder.where_past(column, boolean=boolean)
        return self

    def where_future(self, column: str, *, boolean: str = "AND") -> ModelQueryBuilder[T]:
        self.builder.where_future(column, boolean=boolean)
        return self

    def or_where_past(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.or_where_past(column)
        return self

    def or_where_future(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.or_where_future(column)
        return self

    def where_json_contains(
        self, column: str, value: Any, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[T]:
        self.builder.where_json_contains(column, value, boolean=boolean)
        return self

    def where_json_doesnt_contain(
        self, column: str, value: Any, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[T]:
        self.builder.where_json_doesnt_contain(column, value, boolean=boolean)
        return self

    def where_json_contains_key(
        self, column: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[T]:
        self.builder.where_json_contains_key(column, boolean=boolean)
        return self

    def where_json_doesnt_contain_key(
        self, column: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[T]:
        self.builder.where_json_doesnt_contain_key(column, boolean=boolean)
        return self

    def where_json_length(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.where_json_length(
                column, operator_or_value, boolean=boolean
            )
        else:
            self.builder.where_json_length(
                column, operator_or_value, value, boolean=boolean
            )
        return self

    def or_where_json_contains(self, column: str, value: Any) -> ModelQueryBuilder[T]:
        self.builder.or_where_json_contains(column, value)
        return self

    def or_where_json_doesnt_contain(
        self, column: str, value: Any
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_json_doesnt_contain(column, value)
        return self

    def or_where_json_contains_key(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.or_where_json_contains_key(column)
        return self

    def or_where_json_doesnt_contain_key(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.or_where_json_doesnt_contain_key(column)
        return self

    def or_where_json_length(
        self, column: str, operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[T]:
        if value is _MISSING:
            self.builder.or_where_json_length(column, operator_or_value)
        else:
            self.builder.or_where_json_length(column, operator_or_value, value)
        return self

    def where_group(
        self,
        callback: Callable[[ModelQueryBuilder[T]], Any],
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        """Add a nested WHERE group with explicit boolean grouping (parentheses)."""
        if not callable(callback):
            raise TypeError("WHERE group callback must be callable.")
        if inspect.iscoroutinefunction(callback):
            raise TypeError("WHERE group callback must be synchronous.")

        def _adapted_callback(qb: QueryBuilder) -> Any:
            mqb = self.__class__(self.model_cls)
            mqb.builder = qb
            return callback(mqb)

        self.builder.where_group(_adapted_callback, boolean=boolean)
        return self

    def or_where_group(
        self,
        callback: Callable[[ModelQueryBuilder[T]], Any],
    ) -> ModelQueryBuilder[T]:
        """Add an OR nested WHERE group."""
        return self.where_group(callback, boolean="OR")

    def where_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[T]:
        self.builder.where_in(column, _unwrap_builder_value(values))
        return self

    def or_where_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_in(column, _unwrap_builder_value(values))
        return self

    def where_not_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[T]:
        self.builder.where_not_in(column, _unwrap_builder_value(values))
        return self

    def or_where_not_in(
        self,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_not_in(column, _unwrap_builder_value(values))
        return self

    def where_like(
        self,
        column: str,
        value: str,
        *,
        case_insensitive: bool = False,
        match: str = "contains",
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        self.builder.where_like(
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
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_like(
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
    ) -> ModelQueryBuilder[T]:
        self.builder.where_ilike(column, value, match=match, boolean=boolean)
        return self

    def or_where_ilike(
        self,
        column: str,
        value: str,
        *,
        match: str = "contains",
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_ilike(column, value, match=match)
        return self

    def where_between(
        self, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> ModelQueryBuilder[T]:
        self.builder.where_between(column, values, boolean=boolean)
        return self

    def where_not_between(
        self, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> ModelQueryBuilder[T]:
        self.builder.where_not_between(column, values, boolean=boolean)
        return self

    def or_where_between(
        self, column: str, values: Sequence[Any]
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_between(column, values)
        return self

    def or_where_not_between(
        self, column: str, values: Sequence[Any]
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_not_between(column, values)
        return self

    def where_null(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.where_null(column)
        return self

    def or_where_null(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.or_where_null(column)
        return self

    def where_not_null(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.where_not_null(column)
        return self

    def or_where_not_null(self, column: str) -> ModelQueryBuilder[T]:
        self.builder.or_where_not_null(column)
        return self

    def where_raw(
        self, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.where_raw(sql, bindings)
        return self

    def or_where_raw(
        self, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.or_where_raw(sql, bindings)
        return self

    def join(
        self,
        table: str,
        first: str,
        operator: str,
        second: str,
        type_: str = "INNER",
    ) -> ModelQueryBuilder[T]:
        self.builder.join(table, first, operator, second, type_=type_)
        return self

    def left_join(
        self, table: str, first: str, operator: str, second: str
    ) -> ModelQueryBuilder[T]:
        self.builder.left_join(table, first, operator, second)
        return self

    def right_join(
        self, table: str, first: str, operator: str, second: str
    ) -> ModelQueryBuilder[T]:
        self.builder.right_join(table, first, operator, second)
        return self

    def _register_eager_path(
        self,
        path: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> None:
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Eager-load relation path must be a non-empty string.")
        raw_segments = path.split(".")
        cursor = self._eager_loads
        leaf_node: _EagerLoadNode | None = None
        for seg in raw_segments:
            rel_name, cols = _parse_eager_load_segment(seg)
            if rel_name not in cursor:
                cursor[rel_name] = _EagerLoadNode()
            node = cursor[rel_name]
            if cols is not None:
                if node.columns is None:
                    node.columns = cols
                else:
                    node.columns = tuple(dict.fromkeys([*node.columns, *cols]))
            leaf_node = node
            cursor = node.children
        if callback is not None and leaf_node is not None:
            cb = _validate_sync_callback(callback, context="Eager-load constraint")
            leaf_node.constraints.append(cb)

    def with_(
        self,
        *relations: str
        | Sequence[str]
        | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> ModelQueryBuilder[T]:
        """Eager-load relationships, optionally selecting specific columns or applying constraints."""
        for spec in relations:
            if isinstance(spec, str):
                self._register_eager_path(spec)
            elif isinstance(spec, Mapping):
                for path, cb in spec.items():
                    if not isinstance(path, str):
                        raise TypeError(
                            f"with_() mapping keys must be relation path strings, got {type(path).__name__}."
                        )
                    self._register_eager_path(path, cb)
            elif isinstance(spec, Sequence) and not isinstance(
                spec, (bytes, bytearray, memoryview)
            ):
                for item in spec:
                    if not isinstance(item, str):
                        raise TypeError(
                            f"with_() sequence elements must be relation path strings, got {type(item).__name__}."
                        )
                    self._register_eager_path(item)
            else:
                raise TypeError(
                    f"with_() expects relation names, sequences of names, or mappings of callbacks; got {type(spec).__name__}."
                )
        return self

    def _add_aggregate_spec(self, spec: _RelationAggregateSpec) -> None:
        self._resolve_relation(spec.relation)
        if spec.callback is not None:
            _validate_sync_callback(spec.callback, context=f"with_{spec.fn}()")
        self._with_aggregates = [
            existing for existing in self._with_aggregates if existing.alias != spec.alias
        ]
        self._with_aggregates.append(spec)

    def _with_aggregate_entries(
        self,
        fn: str,
        default_suffix: str,
        relations: tuple[
            str | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None], ...
        ],
    ) -> ModelQueryBuilder[T]:
        for entry in relations:
            if isinstance(entry, str):
                rel_name, alias = _parse_relation_alias(entry, default_suffix)
                self._add_aggregate_spec(
                    _RelationAggregateSpec(
                        relation=rel_name,
                        fn=fn,
                        column=None,
                        alias=alias,
                        callback=None,
                    )
                )
            elif isinstance(entry, Mapping):
                for raw_rel, cb in entry.items():
                    if not isinstance(raw_rel, str):
                        raise TypeError(
                            f"with_{fn}() mapping keys must be relation strings, got {type(raw_rel).__name__}."
                        )
                    rel_name, alias = _parse_relation_alias(raw_rel, default_suffix)
                    self._add_aggregate_spec(
                        _RelationAggregateSpec(
                            relation=rel_name,
                            fn=fn,
                            column=None,
                            alias=alias,
                            callback=cb,
                        )
                    )
            else:
                raise TypeError(
                    f"with_{fn}() expects relation strings or mappings, got {type(entry).__name__}."
                )
        return self

    def _with_column_aggregate(
        self,
        fn: str,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        safe_col = validate_identifier(column, allow_dotted=False, allow_wildcard=False)
        rel_name, alias = _parse_relation_alias(relation, f"{fn}_{safe_col}")
        self._add_aggregate_spec(
            _RelationAggregateSpec(
                relation=rel_name,
                fn=fn,
                column=safe_col,
                alias=alias,
                callback=callback,
            )
        )
        return self

    def with_count(
        self,
        *relations: str | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> ModelQueryBuilder[T]:
        """Add subquery COUNT(*) columns for the specified relationships without loading records."""
        return self._with_aggregate_entries("count", "count", relations)

    def with_exists(
        self,
        *relations: str | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> ModelQueryBuilder[T]:
        """Add subquery EXISTS(...) boolean columns for the specified relationships."""
        return self._with_aggregate_entries("exists", "exists", relations)

    def with_sum(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add a subquery SUM(column) aggregate for the specified relationship."""
        return self._with_column_aggregate("sum", relation, column, callback)

    def with_avg(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add a subquery AVG(column) aggregate for the specified relationship."""
        return self._with_column_aggregate("avg", relation, column, callback)

    def with_min(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add a subquery MIN(column) aggregate for the specified relationship."""
        return self._with_column_aggregate("min", relation, column, callback)

    def with_max(
        self,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add a subquery MAX(column) aggregate for the specified relationship."""
        return self._with_column_aggregate("max", relation, column, callback)

    def with_where_has(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
    ) -> ModelQueryBuilder[T]:
        """Filter parents by relationship existence/constraints and eager-load the same constraint."""
        self.where_has(relation, callback, operator, count)
        clean_relation = relation.strip()
        if "." in clean_relation:
            parts = [part.strip() for part in clean_relation.split(".")]
            for i in range(1, len(parts)):
                prefix = ".".join(parts[:i])
                tail = ".".join(parts[i:])
                self._register_eager_path(
                    prefix,
                    _make_intermediate_where_has_constraint(
                        tail, callback, operator, count
                    ),
                )
        if callback is not None:
            return self.with_({clean_relation: callback})
        return self.with_(clean_relation)

    def limit(self, value: int) -> ModelQueryBuilder[T]:
        self.builder.limit(value)
        return self

    def offset(self, value: int) -> ModelQueryBuilder[T]:
        self.builder.offset(value)
        return self

    def take(self, value: int) -> ModelQueryBuilder[T]:
        self.builder.take(value)
        return self

    def skip(self, value: int) -> ModelQueryBuilder[T]:
        self.builder.skip(value)
        return self

    def group_by(self, *columns: str | Sequence[str]) -> ModelQueryBuilder[T]:
        self.builder.group_by(*columns)
        return self

    def having(
        self,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        self.builder.having(column, operator_or_value, value, boolean=boolean)
        return self

    def or_having(
        self, column: str, operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[T]:
        self.builder.or_having(column, operator_or_value, value)
        return self

    def having_raw(
        self,
        sql: str,
        bindings: Sequence[Any] | None = None,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        self.builder.having_raw(sql, bindings, boolean=boolean)
        return self

    def or_having_raw(
        self, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.or_having_raw(sql, bindings)
        return self

    def select_raw(
        self, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.select_raw(sql, bindings)
        return self

    def select_count(
        self, column: str = "*", alias: str | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.select_count(column, alias)
        return self

    def select_sum(
        self, column: str, alias: str | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.select_sum(column, alias)
        return self

    def select_avg(
        self, column: str, alias: str | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.select_avg(column, alias)
        return self

    def select_min(
        self, column: str, alias: str | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.select_min(column, alias)
        return self

    def select_max(
        self, column: str, alias: str | None = None
    ) -> ModelQueryBuilder[T]:
        self.builder.select_max(column, alias)
        return self

    def distinct(self, *columns: str) -> ModelQueryBuilder[T]:
        """Apply DISTINCT or DISTINCT ON (columns) to the query projection."""
        self.builder.distinct(*columns)
        return self

    def shared_lock(self) -> ModelQueryBuilder[T]:
        self.builder.shared_lock()
        return self

    def lock_for_update(self) -> ModelQueryBuilder[T]:
        self.builder.lock_for_update()
        return self

    def order_by(self, column: str, direction: str = "ASC") -> ModelQueryBuilder[T]:
        self.builder.order_by(column, direction)
        return self

    def latest(self, column: str = "created_at") -> ModelQueryBuilder[T]:
        """Order records descending by the specified column (default: created_at)."""
        self.builder.latest(column)
        return self

    def oldest(self, column: str = "created_at") -> ModelQueryBuilder[T]:
        """Order records ascending by the specified column (default: created_at)."""
        self.builder.oldest(column)
        return self

    def in_random_order(self) -> ModelQueryBuilder[T]:
        """Order records randomly using PostgreSQL RANDOM()."""
        self.builder.in_random_order()
        return self

    def when(
        self,
        condition: Any,
        callback: Callable[[ModelQueryBuilder[T], Any], Any],
        default: Callable[[ModelQueryBuilder[T], Any], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Apply callback if condition is truthy, otherwise apply default callback if provided."""
        if condition:
            res = callback(self, condition)
            return res if isinstance(res, self.__class__) else self
        elif default is not None:
            res = default(self, condition)
            return res if isinstance(res, self.__class__) else self
        return self

    def unless(
        self,
        condition: Any,
        callback: Callable[[ModelQueryBuilder[T], Any], Any],
        default: Callable[[ModelQueryBuilder[T], Any], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Apply callback if condition is falsy, otherwise apply default callback if provided."""
        return self.when(not condition, callback, default)

    def select(self, *columns: str) -> ModelQueryBuilder[T]:
        self.builder.select(*columns)
        return self

    async def count(self, column: str = "*") -> int:
        target_col = "*" if column == "*" else self._qualify_column_if_pivoted(column)
        return await self._qualified_builder().count(target_col)

    async def exists(self) -> bool:
        return await self._qualified_builder().exists()

    async def sum(self, column: str) -> Any:
        return await self._qualified_builder().sum(
            self._qualify_column_if_pivoted(column)
        )

    async def min(self, column: str) -> Any:
        return await self._qualified_builder().min(
            self._qualify_column_if_pivoted(column)
        )

    async def max(self, column: str) -> Any:
        return await self._qualified_builder().max(
            self._qualify_column_if_pivoted(column)
        )

    async def avg(self, column: str) -> Any:
        return await self._qualified_builder().avg(
            self._qualify_column_if_pivoted(column)
        )

    async def get(self) -> ModelCollection[T]:
        rows = await self._compiled_builder().get()
        instances: ModelCollection[T] = ModelCollection()
        pivot_spec = self._pivot_spec

        for row in rows:
            pivot_attrs = (
                _pop_pivot_attrs_from_row(row, pivot_spec)
                if pivot_spec is not None
                else None
            )
            inst = self.model_cls._hydrate(row)
            if pivot_spec is not None and pivot_attrs is not None:
                _attach_pivot_attrs(
                    inst,
                    pivot_spec.accessor,
                    pivot_attrs,
                    explicit_accessor=pivot_spec.explicit_accessor,
                )
            if self._chaperone_spec is not None:
                parent_inst, inverse_name = self._chaperone_spec
                _hydrate_chaperone(parent_inst, inst, inverse_name)
            instances.append(inst)

        if self._eager_loads and instances:
            await self._load_relations(instances)

        return instances

    async def first(self) -> T | None:
        res = await self.clone().limit(1).get()
        return res[0] if res else None

    async def first_or_fail(self) -> T:
        """Fetch the first record or raise ModelNotFoundError if no record matches."""
        instance = await self.first()
        if instance is None:
            raise ModelNotFoundError(model=self.model_cls)
        return instance

    def _projection_builder_for_aggregates(
        self, columns: Sequence[str]
    ) -> QueryBuilder:
        agg_aliases = {spec.alias for spec in self._with_aggregates}
        base = self._qualified_builder()
        proj = base.clone() if base is self.builder else base
        if not proj._distinct:
            selected_cols: list[Any] = []
            for col in columns:
                col_leaf = col.split(".")[-1]
                if col_leaf not in agg_aliases:
                    q_col = self._qualify_column_if_pivoted(col)
                    if q_col not in selected_cols:
                        selected_cols.append(q_col)
            proj._columns = selected_cols
        elif proj._columns != ["*"]:
            for col in columns:
                col_leaf = col.split(".")[-1]
                if col_leaf not in agg_aliases:
                    q_col = self._qualify_column_if_pivoted(col)
                    if q_col not in proj._columns:
                        proj._columns.append(q_col)
        for idx, spec in enumerate(self._with_aggregates):
            proj._columns.append(self._compile_aggregate_subquery(spec, idx))
        return proj

    async def value(self, column: str) -> Any | None:
        """Fetch the value of a single column from the first matching row."""
        if not self._with_aggregates:
            return await self._qualified_builder().value(
                self._qualify_column_if_pivoted(column)
            )
        self.builder._ensure_not_union("value")
        col = validate_identifier(column, allow_dotted=True, allow_wildcard=False)
        col_name = col.split(".")[-1]
        row = await self._projection_builder_for_aggregates([col]).limit(1).first()
        if row is None:
            return None
        return row.get(col_name, row.get(col))

    @overload
    async def pluck(self, column: str, key: None = None) -> list[Any]: ...

    @overload
    async def pluck(self, column: str, key: str) -> dict[Any, Any]: ...

    async def pluck(
        self, column: str, key: str | None = None
    ) -> list[Any] | dict[Any, Any]:
        """Retrieve an array or dictionary of values for a single column."""
        if not self._with_aggregates:
            q_col = self._qualify_column_if_pivoted(column)
            if key is None:
                return await self._qualified_builder().pluck(q_col)
            q_key = self._qualify_column_if_pivoted(key)
            return await self._qualified_builder().pluck(q_col, key=q_key)
        self.builder._ensure_not_union("pluck")
        col = validate_identifier(column, allow_dotted=True, allow_wildcard=False)
        col_name = col.split(".")[-1]
        if key is not None:
            k_col = validate_identifier(key, allow_dotted=True, allow_wildcard=False)
            k_name = k_col.split(".")[-1]
            rows = await self._projection_builder_for_aggregates([col, k_col]).get()
            return {
                r.get(k_name, r.get(k_col)): r.get(col_name, r.get(col))
                for r in rows
            }
        rows = await self._projection_builder_for_aggregates([col]).get()
        return [r.get(col_name, r.get(col)) for r in rows]

    async def increment(
        self, column: str, amount: float = 1, extra: Mapping[str, Any] | None = None
    ) -> str:
        """Atomically increment a column in matching database rows."""
        return await self.builder.increment(column, amount, extra=extra)

    async def decrement(
        self, column: str, amount: float = 1, extra: Mapping[str, Any] | None = None
    ) -> str:
        """Atomically decrement a column in matching database rows."""
        return await self.builder.decrement(column, amount, extra=extra)

    async def chunk(
        self,
        count: int,
        callback: Callable[[list[T]], Awaitable[bool | None] | bool | None],
    ) -> bool:
        """
        Process hydrated model records in batches of size count via limit and offset.
        Returning False from callback terminates iteration early.
        """
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("Chunk count must be an integer >= 1.")

        base_query = self.clone()
        base_query.builder._limit_value = None
        base_query.builder._offset_value = None

        page = 1
        while True:
            results = await base_query.clone().offset((page - 1) * count).limit(count).get()
            if not results:
                break

            callback_res = callback(results)
            if inspect.isawaitable(callback_res):
                callback_res = await callback_res

            if callback_res is False:
                return False

            if len(results) < count:
                break
            page += 1

        return True

    async def chunk_by_id(
        self,
        count: int,
        callback: Callable[[list[T]], Awaitable[bool | None] | bool | None],
        column: str | None = None,
    ) -> bool:
        """
        Process hydrated model records in batches ordered by ID, advancing past the last observed ID.
        Safe against record updates/deletions during iteration.
        """
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("Chunk count must be an integer >= 1.")

        target_column = self.model_cls.__primary_key__ if column is None else column
        col = validate_identifier(target_column, allow_dotted=False, allow_wildcard=False)
        last_id: Any = None
        base_query = self.clone()
        base_query.builder._limit_value = None
        base_query.builder._offset_value = None

        while True:
            query = base_query.clone().order_by(col, "ASC").limit(count)
            if last_id is not None:
                query = query.where(col, ">", last_id)

            results = await query.get()
            if not results:
                break

            last_record = results[-1]
            if not hasattr(last_record, col) and col not in last_record.get_attributes():
                raise QueryError(
                    f"Column '{col}' not present on model for chunk_by_id cursor advancement."
                )
            last_id = getattr(last_record, col, None)

            callback_res = callback(results)
            if inspect.isawaitable(callback_res):
                callback_res = await callback_res

            if callback_res is False:
                return False

            if len(results) < count:
                break

        return True

    async def upsert(
        self,
        values: Sequence[Mapping[str, Any]],
        unique_by: Sequence[str] | str,
        update_columns: Sequence[str] | None = None,
    ) -> int:
        """Perform a PostgreSQL INSERT ... ON CONFLICT (unique_by) DO UPDATE / DO NOTHING."""
        return await self.builder.upsert(values, unique_by, update_columns=update_columns)

    async def paginate(
        self, per_page: int = 15, page: int = 1
    ) -> Paginator[T]:
        """
        Execute the model query with length-aware pagination, counting total records/groups.
        """
        self.builder._ensure_lock_has_transaction()
        if isinstance(page, bool) or not isinstance(page, int):
            raise TypeError("page must be an integer.")
        if page < 1:
            raise ValueError("page must be >= 1.")
        if isinstance(per_page, bool) or not isinstance(per_page, int):
            raise TypeError("per_page must be an integer.")
        if per_page < 1:
            raise ValueError("per_page must be >= 1.")

        offset = (page - 1) * per_page

        count_builder = self.clone()
        count_builder.builder._limit_value = None
        count_builder.builder._offset_value = None
        count_builder.builder._order_column = None
        count_builder.builder._order_name = None
        count_builder.builder._order_random = False
        count_builder.builder._lock = None

        if (
            count_builder.builder._groups
            or count_builder.builder._havings
            or count_builder.builder._raw_havings
        ):
            if (
                count_builder.builder._columns == ["*"]
                and count_builder.builder._groups
            ):
                count_builder.builder._columns = list(count_builder.builder._groups)

            inner_sql, inner_bindings = count_builder._compiled_builder().to_sql(1)
            count_sql = f"SELECT COUNT(*) AS total FROM ({inner_sql}) AS grouped_results"
            conn = await count_builder.builder._connection()
            try:
                val = await conn.fetchval(count_sql, *inner_bindings)
                total = int(val or 0)
            finally:
                await count_builder.builder._release(conn)
        else:
            total = await count_builder.count()

        data_builder = self.clone()
        data_builder.limit(per_page).offset(offset)
        items = await data_builder.get()

        last_page = max(1, math.ceil(total / per_page))
        return Paginator(
            items=items,
            total=total,
            per_page=per_page,
            current_page=page,
            last_page=last_page,
        )

    async def simple_paginate(
        self, per_page: int = 15, page: int = 1
    ) -> SimplePaginator[T]:
        """
        Execute the model query with lightweight pagination without counting total records.
        """
        if isinstance(page, bool) or not isinstance(page, int):
            raise TypeError("page must be an integer.")
        if page < 1:
            raise ValueError("page must be >= 1.")
        if isinstance(per_page, bool) or not isinstance(per_page, int):
            raise TypeError("per_page must be an integer.")
        if per_page < 1:
            raise ValueError("per_page must be >= 1.")

        offset = (page - 1) * per_page

        data_builder = self.clone()
        data_builder.limit(per_page + 1).offset(offset)
        raw_items = await data_builder.get()

        has_more = len(raw_items) > per_page
        items = raw_items[:per_page] if has_more else raw_items

        return SimplePaginator(
            items=items,
            per_page=per_page,
            current_page=page,
            has_more=has_more,
        )

    async def insert_returning(
        self,
        data: Mapping[str, Any],
        *,
        returning: Sequence[str] | str | None = None,
        allow_default_values: bool = False,
    ) -> dict[str, Any]:
        return await self.builder.insert_returning(
            data, returning=returning, allow_default_values=allow_default_values
        )

    @overload
    async def insert(self, data: Mapping[str, Any], *, returning: None = None) -> int: ...

    @overload
    async def insert(
        self, data: Mapping[str, Any], *, returning: Sequence[str] | str
    ) -> Any: ...

    async def insert(
        self,
        data: Mapping[str, Any],
        *,
        returning: Sequence[str] | str | None = None,
    ) -> Any:
        return await self.builder.insert(data, returning=returning)

    async def update(self, data: Mapping[str, Any] | BaseSchema) -> str:
        if _is_schema_instance(data):
            return await self.builder.update(data.to_dict(exclude_unset=True))
        if isinstance(data, Mapping):
            return await self.builder.update(data)
        raise TypeError(
            f"update() expects a mapping or BaseSchema, got {type(data).__name__}."
        )

    async def delete(self) -> str:
        return await self.builder.delete()

    def _prepare_relation_subquery(
        self,
        rel: Relation[Any],
        rel_name: str,
        sub_mqb: ModelQueryBuilder[Any],
        *,
        outer_table: str,
        sub_table: str,
    ) -> tuple[str, str]:
        owner_cls = self.model_cls
        target_cls = rel.get_target_model()
        if isinstance(rel, (HasOne, HasMany)):
            fk = validate_identifier(
                rel.foreign_key or f"{snake_case(owner_cls.__name__)}_id",
                allow_dotted=False,
                allow_wildcard=False,
            )
            local_key = validate_identifier(
                rel._resolve_local_key(owner_cls),
                allow_dotted=False,
                allow_wildcard=False,
            )
            return f"{outer_table}.{local_key}", f"{sub_table}.{fk}"
        if isinstance(rel, BelongsTo):
            rel_attr = rel.name or rel_name
            fk = validate_identifier(
                rel.foreign_key or f"{snake_case(rel_attr)}_id",
                allow_dotted=False,
                allow_wildcard=False,
            )
            owner_key = validate_identifier(
                rel._resolve_owner_key(target_cls),
                allow_dotted=False,
                allow_wildcard=False,
            )
            return f"{outer_table}.{fk}", f"{sub_table}.{owner_key}"
        if isinstance(rel, BelongsToMany):
            parent_key = validate_identifier(
                rel._resolve_parent_key(owner_cls),
                allow_dotted=False,
                allow_wildcard=False,
            )
            related_key = validate_identifier(
                rel._resolve_related_key(target_cls),
                allow_dotted=False,
                allow_wildcard=False,
            )
            pivot_table = validate_identifier(
                rel._resolve_pivot_table(owner_cls),
                allow_dotted=False,
                allow_wildcard=False,
            )
            fpk = validate_identifier(
                rel.foreign_pivot_key or f"{snake_case(owner_cls.__name__)}_id",
                allow_dotted=False,
                allow_wildcard=False,
            )
            rpk = validate_identifier(
                rel.related_pivot_key or f"{snake_case(target_cls.__name__)}_id",
                allow_dotted=False,
                allow_wildcard=False,
            )
            sub_mqb.builder.join(
                pivot_table,
                f"{sub_table}.{related_key}",
                "=",
                f"{pivot_table}.{rpk}",
            )
            return f"{outer_table}.{parent_key}", f"{pivot_table}.{fpk}"
        raise TypeError(
            f"Unsupported relation type '{type(rel).__name__}' for relation queries."
        )

    def _compile_aggregate_subquery(
        self, spec: _RelationAggregateSpec, idx: int
    ) -> _SelectSubquery:
        rel = self._resolve_relation(spec.relation)
        owner_cls = self.model_cls
        outer_ref_table = self.builder._table_alias or owner_cls.__table__
        target_cls = rel.get_target_model()
        target_table = target_cls.__table__

        sub_qb = target_cls.query()
        if target_table == outer_ref_table:
            sub_alias = f"__sp_agg_{idx}"
            sub_qb.builder._table_alias = sub_alias
            sub_table_ref = sub_alias
        else:
            sub_table_ref = target_table

        owner_col, sub_link_col = self._prepare_relation_subquery(
            rel,
            spec.relation,
            sub_qb,
            outer_table=outer_ref_table,
            sub_table=sub_table_ref,
        )
        sub_qb.where_column(sub_link_col, "=", owner_col)

        target_fields = target_cls.__fields__
        needs_alias_rewrite = sub_table_ref != target_table
        needs_bare_qualify = needs_alias_rewrite or isinstance(rel, BelongsToMany)
        target_prefix = f"{target_table}."

        def _rewrite_inner_col(col: str) -> str:
            if needs_alias_rewrite and col.startswith(target_prefix):
                return f"{sub_table_ref}.{col[len(target_prefix):]}"
            if needs_bare_qualify and "." not in col and col in target_fields:
                return f"{sub_table_ref}.{col}"
            return col

        mod_probe = target_cls.query()
        rel._apply_modifiers(
            mod_probe,
            owner_cls=owner_cls,
            include_select=False,
            include_order=False,
            include_limit=False,
        )
        if needs_bare_qualify:
            mod_probe.builder._rewrite_column_references(_rewrite_inner_col)
        sub_qb._merge_constraints_from(
            mod_probe,
            include_select=False,
            include_order=False,
            include_limit=False,
        )

        if spec.callback is not None:
            probe = target_cls.query()
            res = spec.callback(probe)
            if isinstance(res, ModelQueryBuilder):
                probe = res
            if needs_bare_qualify:
                probe.builder._rewrite_column_references(_rewrite_inner_col)
            sub_qb._merge_constraints_from(
                probe,
                include_select=False,
                include_order=False,
                include_limit=False,
            )

        sub_qb.builder._order_column = None
        sub_qb.builder._order_name = None
        sub_qb.builder._order_random = False
        sub_qb.builder._limit_value = None
        sub_qb.builder._offset_value = None
        sub_qb.builder._lock = None
        sub_qb._eager_loads.clear()

        if spec.fn == "count":
            sub_qb.builder.select_raw("COUNT(*)")
            return _SelectSubquery(sub_qb.builder, alias=spec.alias, exists_mode=False)
        if spec.fn == "exists":
            sub_qb.builder.select_raw("1")
            return _SelectSubquery(sub_qb.builder, alias=spec.alias, exists_mode=True)

        safe_col = validate_identifier(
            spec.column or "", allow_dotted=False, allow_wildcard=False
        )
        quoted_col = quote_identifier(f"{sub_table_ref}.{safe_col}", allow_wildcard=False)
        sub_qb.builder.select_raw(f"{spec.fn.upper()}({quoted_col})")
        return _SelectSubquery(sub_qb.builder, alias=spec.alias, exists_mode=False)

    def _resolve_relation(self, name: str) -> Relation[Any]:
        """Resolve a defined relation on ``self.model_cls`` (supporting camelCase/snake_case)."""
        return self.model_cls._resolve_relation_config(name)

    def _apply_relation_existence(
        self,
        relation: str,
        operator: str = ">=",
        count: int = 1,
        *,
        boolean: str = "AND",
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        if callback is not None:
            if not callable(callback):
                raise TypeError("Relation query constraint callback must be callable.")
            if inspect.iscoroutinefunction(callback):
                raise TypeError(
                    "Relation query callbacks passed to has()/where_has() must be synchronous."
                )

        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("Relation existence count must be a non-negative integer.")

        normalized_op = "=" if operator == "==" else operator.strip()
        if normalized_op not in {">=", ">", "=", "<", "<=", "!="}:
            raise ValueError(f"Unsupported relation count operator: {operator!r}")

        boolean_upper = boolean.strip().upper()
        if boolean_upper not in {"AND", "OR"}:
            raise ValueError(f"Unsupported boolean operator: {boolean!r}")

        matches_zero = (
            (normalized_op == ">=" and count == 0)
            or (normalized_op == "=" and count == 0)
            or (normalized_op == "<=")
            or (normalized_op == "<" and count >= 1)
            or (normalized_op == "!=" and count >= 1)
        )
        impossible_positive = (
            (normalized_op == "=" and count == 0)
            or (normalized_op == "<=" and count == 0)
            or (normalized_op == "<" and count <= 1)
        )

        clean_relation = relation.strip()
        if "." in clean_relation:
            head, tail = clean_relation.split(".", 1)
            if matches_zero and impossible_positive:
                return self._apply_relation_existence(
                    head,
                    normalized_op,
                    count,
                    boolean=boolean_upper,
                    callback=lambda q: q.has(tail, callback=callback),
                )
            return self._apply_relation_existence(
                head,
                ">=",
                1,
                boolean=boolean_upper,
                callback=lambda q: q.has(tail, normalized_op, count, callback=callback),
            )

        rel = self._resolve_relation(clean_relation)
        owner_cls = self.model_cls
        owner_table = owner_cls.__table__
        target_cls = rel.get_target_model()
        target_table = target_cls.__table__

        base_sub_mqb = target_cls.query()
        owner_col, sub_link_col = self._prepare_relation_subquery(
            rel,
            clean_relation,
            base_sub_mqb,
            outer_table=owner_table,
            sub_table=target_table,
        )

        base_sub_mqb.where_not_null(sub_link_col)
        is_b2m = isinstance(rel, BelongsToMany)
        target_fields = target_cls.__fields__

        def _qualify_b2m_col(col: str) -> str:
            if "." not in col and col in target_fields:
                return f"{target_table}.{col}"
            return col

        mod_probe = target_cls.query()
        rel._apply_modifiers(
            mod_probe,
            owner_cls=owner_cls,
            include_order=False,
            include_limit=False,
        )
        if is_b2m:
            mod_probe.builder._rewrite_column_references(_qualify_b2m_col)
        base_sub_mqb._merge_constraints_from(
            mod_probe,
            include_select=False,
            include_order=False,
            include_limit=False,
        )
        if callback is not None:
            probe = target_cls.query()
            res = callback(probe)
            if isinstance(res, ModelQueryBuilder):
                probe = res
            if is_b2m:
                probe.builder._rewrite_column_references(_qualify_b2m_col)
            base_sub_mqb._merge_constraints_from(
                probe,
                include_select=False,
                include_order=False,
                include_limit=False,
            )

        base_sub_mqb.builder._order_column = None
        base_sub_mqb.builder._order_name = None
        base_sub_mqb.builder._order_random = False
        base_sub_mqb.builder._limit_value = None
        base_sub_mqb.builder._offset_value = None
        base_sub_mqb.builder._lock = None

        all_sub_mqb = base_sub_mqb.clone()
        all_sub_mqb.builder.select(sub_link_col)

        positive_sub_mqb = base_sub_mqb.clone()
        positive_sub_mqb.builder.select(sub_link_col).group_by(sub_link_col).having_raw(
            f"COUNT(*) {normalized_op} ?", [count]
        )

        if not matches_zero:
            self.builder.where_in(
                owner_col, positive_sub_mqb.builder, boolean=boolean_upper
            )
            return self

        def _zero_or_partial_group(qb: QueryBuilder) -> None:
            qb.where_null(owner_col).or_where_not_in(owner_col, all_sub_mqb.builder)
            if not impossible_positive:
                qb.or_where_in(owner_col, positive_sub_mqb.builder)

        self.builder.where_group(_zero_or_partial_group, boolean=boolean_upper)
        return self

    def has(
        self,
        relation: str,
        operator: str = ">=",
        count: int = 1,
        *,
        boolean: str = "AND",
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Filter records by the existence/count of related models."""
        return self._apply_relation_existence(
            relation,
            operator,
            count,
            boolean=boolean,
            callback=callback,
        )

    def or_has(
        self,
        relation: str,
        operator: str = ">=",
        count: int = 1,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add an OR relationship existence/count condition."""
        return self.has(relation, operator, count, boolean="OR", callback=callback)

    def doesnt_have(
        self,
        relation: str,
        *,
        boolean: str = "AND",
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Filter records that do not have matching related models."""
        return self.has(relation, "<", 1, boolean=boolean, callback=callback)

    def or_doesnt_have(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add an OR negated relationship existence condition."""
        return self.doesnt_have(relation, boolean="OR", callback=callback)

    def where_has(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        """Filter records by related model existence with an optional query callback."""
        return self.has(relation, operator, count, boolean=boolean, callback=callback)

    def or_where_has(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
    ) -> ModelQueryBuilder[T]:
        """Add an OR constrained relationship existence condition."""
        return self.where_has(relation, callback, operator, count, boolean="OR")

    def where_doesnt_have(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        """Filter records lacking related models matching the optional query callback."""
        return self.doesnt_have(relation, boolean=boolean, callback=callback)

    def or_where_doesnt_have(
        self,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add an OR negated constrained relationship existence condition."""
        return self.where_doesnt_have(relation, callback, boolean="OR")

    def _resolve_attached_relation(
        self, target_cls: type[Model], relation: str | None
    ) -> Relation[Any]:
        if relation is not None:
            rel = self._resolve_relation(relation)
            rel_target = rel.get_target_model()
            if not issubclass(target_cls, rel_target):
                raise TypeError(
                    f"Relation '{relation}' on {self.model_cls.__name__} targets "
                    f"{rel_target.__name__}, not {target_cls.__name__}."
                )
            return rel

        candidates: list[Relation[Any]] = []
        fallback_candidates: list[Relation[Any]] = []
        for rel in self.model_cls.__relations_config__.values():
            try:
                rel_target = rel.get_target_model()
            except RuntimeError:
                continue
            if not issubclass(target_cls, rel_target):
                continue
            if isinstance(rel, (BelongsTo, BelongsToMany)):
                candidates.append(rel)
            else:
                fallback_candidates.append(rel)

        pool = candidates if candidates else fallback_candidates
        if not pool:
            raise ValueError(
                f"No relationship on {self.model_cls.__name__} targets {target_cls.__name__}."
            )
        if len(pool) == 1:
            return pool[0]

        singular = snake_case(target_cls.__name__)
        plural = pluralize(singular)
        for preferred in (singular, plural):
            for rel in pool:
                if rel.name == preferred:
                    return rel

        names = ", ".join(rel.name for rel in pool)
        raise ValueError(
            f"Multiple relationships on {self.model_cls.__name__} target "
            f"{target_cls.__name__} ({names}); pass an explicit 'relation' name."
        )

    def where_attached_to(
        self,
        model_or_models: Model | Sequence[Model],
        relation: str | None = None,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        """Filter records attached to the given related model or sequence of models."""
        boolean_upper = boolean.strip().upper()
        if boolean_upper not in {"AND", "OR"}:
            raise ValueError(f"Unsupported boolean operator: {boolean!r}")

        if isinstance(model_or_models, Model):
            models: list[Model] = [model_or_models]
        elif (
            isinstance(model_or_models, Sequence)
            and not isinstance(model_or_models, (str, bytes, bytearray, memoryview))
        ):
            models = list(model_or_models)
        else:
            raise TypeError(
                f"where_attached_to() expects a Model or sequence of Models, "
                f"got {type(model_or_models).__name__}."
            )

        if not models:
            self.builder.where_raw("1 = 0", boolean=boolean_upper)
            return self

        first_cls = models[0].__class__
        for item in models:
            if not isinstance(item, Model):
                raise TypeError(
                    f"where_attached_to() items must be Model instances, got {type(item).__name__}."
                )
            if item.__class__ is not first_cls:
                raise TypeError(
                    "where_attached_to() requires all models in the sequence to have the same Model type."
                )

        rel = self._resolve_attached_relation(first_cls, relation)
        if isinstance(rel, BelongsTo):
            fk = validate_identifier(
                rel.foreign_key or f"{snake_case(rel.name)}_id",
                allow_dotted=False,
                allow_wildcard=False,
            )
            owner_key = validate_identifier(
                rel._resolve_owner_key(first_cls),
                allow_dotted=False,
                allow_wildcard=False,
            )
            keys = list(
                dict.fromkeys(
                    getattr(m, owner_key, None)
                    for m in models
                    if getattr(m, owner_key, None) is not None
                )
            )
            if not keys:
                self.builder.where_raw("1 = 0", boolean=boolean_upper)
                return self
            if not rel._query_modifiers:
                col_ref = f"{self.model_cls.__table__}.{fk}"
                self.builder.where_in(col_ref, keys, boolean=boolean_upper)
                return self
            return self.where_has(
                rel.name,
                lambda q: q.where_in(f"{first_cls.__table__}.{owner_key}", keys),
                boolean=boolean_upper,
            )

        if isinstance(rel, BelongsToMany):
            related_key = validate_identifier(
                rel._resolve_related_key(first_cls),
                allow_dotted=False,
                allow_wildcard=False,
            )
            keys = list(
                dict.fromkeys(
                    getattr(m, related_key, None)
                    for m in models
                    if getattr(m, related_key, None) is not None
                )
            )
            if not keys:
                self.builder.where_raw("1 = 0", boolean=boolean_upper)
                return self
            return self.where_has(
                rel.name,
                lambda q: q.where_in(f"{first_cls.__table__}.{related_key}", keys),
                boolean=boolean_upper,
            )

        if isinstance(rel, (HasOne, HasMany)):
            child_key = validate_identifier(
                getattr(first_cls, "__primary_key__", "id"),
                allow_dotted=False,
                allow_wildcard=False,
            )
            keys = list(
                dict.fromkeys(
                    getattr(m, child_key, None)
                    for m in models
                    if getattr(m, child_key, None) is not None
                )
            )
            if not keys:
                self.builder.where_raw("1 = 0", boolean=boolean_upper)
                return self
            return self.where_has(
                rel.name,
                lambda q: q.where_in(f"{first_cls.__table__}.{child_key}", keys),
                boolean=boolean_upper,
            )

        raise TypeError(
            f"Unsupported relation type '{type(rel).__name__}' for where_attached_to()."
        )

    def or_where_attached_to(
        self,
        model_or_models: Model | Sequence[Model],
        relation: str | None = None,
    ) -> ModelQueryBuilder[T]:
        """Add an OR relationship filter matching records attached to the given model(s)."""
        return self.where_attached_to(model_or_models, relation, boolean="OR")

    def where_relation(
        self,
        relation: str,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[T]:
        """Shorthand for filtering a relationship by a single column condition."""
        if value is _MISSING:
            return self.where_has(
                relation,
                lambda q: q.where(column, operator_or_value),
                boolean=boolean,
            )
        return self.where_has(
            relation,
            lambda q: q.where(column, operator_or_value, value),
            boolean=boolean,
        )

    def or_where_relation(
        self,
        relation: str,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
    ) -> ModelQueryBuilder[T]:
        """Add an OR shorthand relationship filter for a single column condition."""
        return self.where_relation(
            relation, column, operator_or_value, value, boolean="OR"
        )

    def __await__(self) -> Generator[Any, None, ModelCollection[T]]:
        return self.get().__await__()

    async def _load_relations(self, instances: list[T]) -> None:
        if not instances or not self._eager_loads:
            return

        for top_name, node in self._eager_loads.items():
            relation = self._resolve_relation(top_name)
            await relation.eager_load(
                instances,
                columns=node.columns,
                constraints=node.constraints,
            )

            if node.children:
                related_items: list[Model] = []
                for inst in instances:
                    val = inst._loaded_relations.get(relation.name)
                    if isinstance(val, list):
                        related_items.extend(
                            item for item in val if isinstance(item, Model)
                        )
                    elif isinstance(val, Model):
                        related_items.append(val)

                if related_items:
                    target_model = relation.get_target_model()
                    sub_builder = target_model.query()
                    _merge_eager_load_tree(sub_builder._eager_loads, node.children)
                    await sub_builder._load_relations(related_items)


def _validate_model_vector(field_name: str, value: Any, dimensions: int) -> list[float]:
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"Field '{field_name}' must be a list of floats, got {type(value).__name__}")
    if len(value) != dimensions:
        raise ValueError(
            f"Field '{field_name}' vector dimension {len(value)} does not match expected {dimensions}"
        )
    parsed: list[float] = []
    for idx, x in enumerate(value):
        if not isinstance(x, (int, float)) or isinstance(x, bool):
            raise TypeError(f"Field '{field_name}' element at index {idx} must be a number, got {type(x).__name__}")
        fx = float(x)
        if math.isnan(fx) or math.isinf(fx):
            raise ValueError(f"Field '{field_name}' element at index {idx} is NaN or Infinite.")
        parsed.append(fx)
    return parsed


class Model:
    """Active Record base model with typed attributes, dirty tracking, and relationship support."""

    __table__: ClassVar[str]
    __primary_key__: ClassVar[str] = "id"
    __fillable__: ClassVar[set[str] | list[str] | tuple[str, ...] | None] = None
    __guarded__: ClassVar[set[str] | list[str] | tuple[str, ...] | None] = None
    __hidden__: ClassVar[set[str] | list[str] | tuple[str, ...]] = ()
    __factory__: ClassVar[type[Factory[Any]] | None] = None
    _is_swiftpy_model: ClassVar[bool] = True
    strict_events: ClassVar[bool] = False
    prevent_lazy_loading: ClassVar[bool] = False

    __fields__: ClassVar[dict[str, Any]]
    __field_defaults__: ClassVar[dict[str, Any]]
    __field_factories__: ClassVar[dict[str, Any]]
    __vector_fields__: ClassVar[dict[str, VectorFieldInfo]]
    __relations_config__: ClassVar[dict[str, Relation[Any]]]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)

        # Validate primary key declaration (composite keys are explicitly unsupported)
        raw_pk = getattr(cls, "__primary_key__", "id")
        if not isinstance(raw_pk, str) or "," in raw_pk or not raw_pk.strip():
            raise PrimaryKeyError(
                f"Composite or non-string primary keys are not supported on {cls.__name__}; "
                "__primary_key__ must be a single valid column identifier."
            )
        cls.__primary_key__ = validate_identifier(raw_pk, param_name="__primary_key__")

        # Determine table name if not explicitly set (overridable via __table__)
        if "__table__" not in cls.__dict__:
            cls.__table__ = pluralize(snake_case(cls.__name__))

        # Inherit fields from parent Model classes
        fields: dict[str, Any] = {}
        defaults: dict[str, Any] = {}
        factories: dict[str, Any] = {}

        for base in reversed(cls.__mro__[1:]):
            fields.update(getattr(base, "__fields__", {}))
            defaults.update(getattr(base, "__field_defaults__", {}))
            factories.update(getattr(base, "__field_factories__", {}))

        # Resolve typed class attributes using typing.get_type_hints
        globalns = getattr(inspect.getmodule(cls), "__dict__", {})
        localns: dict[str, Any] = {
            name: next(reversed(variants.values()))
            for name, variants in _MODEL_REGISTRY.items()
        }
        localns[cls.__name__] = cls

        try:
            resolved_hints = get_type_hints(cls, globalns=globalns, localns=localns)
        except (NameError, TypeError):
            resolved_hints = inspect.get_annotations(cls, eval_str=False)

        for name, hint in resolved_hints.items():
            if name.startswith("__"):
                continue
            if get_origin(hint) is ClassVar:
                continue

            fields[name] = hint
            if name in cls.__dict__:
                val = cls.__dict__[name]
                if isinstance(val, VectorFieldInfo):
                    pass
                elif isinstance(val, FieldInfo):
                    if val.primary_key:
                        cls.__primary_key__ = name
                    if val.default_factory is not None:
                        factories[name] = val.default_factory
                    elif val.default is not _MISSING:
                        defaults[name] = val.default
                elif callable(val) and not isinstance(val, (classmethod, staticmethod, property)):
                    factories[name] = val
                else:
                    defaults[name] = val

        for name, val in cls.__dict__.items():
            if name.startswith("__") or name in fields:
                continue
            if isinstance(val, VectorFieldInfo):
                fields[name] = list[float]
            elif isinstance(val, FieldInfo):
                fields[name] = Any
                if val.primary_key:
                    cls.__primary_key__ = name
                if val.default_factory is not None:
                    factories[name] = val.default_factory
                elif val.default is not _MISSING:
                    defaults[name] = val.default

        # Guarantee primary key field presence
        if cls.__primary_key__ not in fields:
            fields[cls.__primary_key__] = int

        cls.__fields__ = fields
        cls.__field_defaults__ = defaults
        cls.__field_factories__ = factories

        # Discover Vector fields
        vectors: dict[str, VectorFieldInfo] = {}
        for base in reversed(cls.__mro__[1:]):
            vectors.update(getattr(base, "__vector_fields__", {}))
        for name, val in cls.__dict__.items():
            if isinstance(val, VectorFieldInfo):
                vectors[name] = val
        cls.__vector_fields__ = vectors

        # Inherit relations from ancestors and discover newly declared relations
        relations: dict[str, Relation[Any]] = {}
        for base in reversed(cls.__mro__[1:]):
            relations.update(getattr(base, "__relations_config__", {}))

        for name, value in list(cls.__dict__.items()):
            if isinstance(value, Relation):
                value.name = name
                value.owner_cls = cls
                relations[name] = value
                setattr(cls, name, RelationDescriptor(name, value))

        cls.__relations_config__ = relations

        # Register model globally under bare name and fully qualified name
        qualname = f"{cls.__module__}.{cls.__qualname__}"
        _MODEL_REGISTRY.setdefault(cls.__name__, {})[qualname] = cls

    def fill(self, **attributes: Any) -> Self:
        """Mass-assign attributes to the model instance after validating mass assignment rules."""
        guarded = getattr(self, "__guarded__", None)
        fillable = getattr(self, "__fillable__", None)

        if guarded is None and fillable is None:
            raise MassAssignmentError(
                f"Model '{self.__class__.__name__}' has no __fillable__ or __guarded__ declared; "
                "mass assignment is denied by default (Decision D-4). "
                "Declare __fillable__ or set __guarded__ = []."
            )

        for key, val in attributes.items():
            if key.startswith("_"):
                raise MassAssignmentError(
                    f"Cannot mass-assign private attribute '{key}'."
                )
            if key not in self.__fields__ and key not in getattr(self, "__relations_config__", {}):
                raise MassAssignmentError(
                    f"Unknown attribute '{key}' for model '{self.__class__.__name__}'."
                )

            if guarded is not None:
                if key in guarded:
                    raise MassAssignmentError(
                        f"Attribute '{key}' is guarded on model '{self.__class__.__name__}'."
                    )
                setattr(self, key, val)
                self._init_keys.add(key)
            elif fillable is not None:
                if key in fillable or key == self.__primary_key__:
                    setattr(self, key, val)
                    self._init_keys.add(key)
                # Unlisted fields in fillable are omitted/ignored
        return self

    def force_fill(self, **attributes: Any) -> Self:
        """Mass-assign attributes bypassing fillable/guarded rules (still checks private/unknown)."""
        for key, val in attributes.items():
            if key.startswith("_"):
                raise MassAssignmentError(
                    f"Cannot mass-assign private attribute '{key}'."
                )
            if key not in self.__fields__ and key not in getattr(self, "__relations_config__", {}):
                raise MassAssignmentError(
                    f"Unknown attribute '{key}' for model '{self.__class__.__name__}'."
                )
            setattr(self, key, val)
            self._init_keys.add(key)
        return self

    @classmethod
    def _hydrate(cls, row: dict[str, Any]) -> Self:
        """Hydrate a model instance from raw database columns without mass-assignment checks."""
        inst = cls.__new__(cls)
        inst._loaded_relations = {}
        inst._exists = True
        inst._original = {}
        inst._init_keys = set(row.keys())
        inst._modified_keys = set()
        inst._temp_visible = set()
        inst._temp_hidden = set()
        inst._extra_attributes = {}
        inst._pivots = {}

        for name in cls.__fields__:
            if name in row:
                setattr(inst, name, cls._coerce_db_value(name, row[name]))
            elif name in cls.__field_factories__:
                setattr(inst, name, cls.__field_factories__[name]())
            elif name in cls.__field_defaults__:
                setattr(inst, name, copy.deepcopy(cls.__field_defaults__[name]))
            else:
                setattr(inst, name, None)

        for name, val in row.items():
            if name not in cls.__fields__:
                inst._extra_attributes[name] = val
                setattr(inst, name, val)

        inst._mark_persisted(row.keys())
        return inst

    def __init__(self, **kwargs: Any) -> None:
        self._loaded_relations: dict[str, Sequence[Model] | Model | None] = {}
        self._exists: bool = False
        self._original: dict[str, Any] = {}
        self._init_keys: set[str] = set()
        self._modified_keys: set[str] = set()
        self._temp_visible: set[str] = set()
        self._temp_hidden: set[str] = set()
        self._extra_attributes: dict[str, Any] = {}
        self._pivots: dict[str, Any] = {}

        for name in self.__fields__:
            if name in self.__field_factories__:
                setattr(self, name, self.__field_factories__[name]())
            elif name in self.__field_defaults__:
                setattr(self, name, copy.deepcopy(self.__field_defaults__[name]))
            else:
                setattr(self, name, None)

        if kwargs:
            self.fill(**kwargs)

    def __setattr__(self, name: str, value: Any) -> None:
        if hasattr(self, "__vector_fields__") and name in self.__vector_fields__ and value is not None:
            v_info = self.__vector_fields__[name]
            value = _validate_model_vector(name, value, v_info.dimensions)
        if (
            hasattr(self, "_exists")
            and self._exists
            and name in getattr(self, "__fields__", {})
        ):
            orig = getattr(self, "_original", None)
            if orig is not None and name not in orig:
                if not hasattr(self, "_modified_keys"):
                    self._modified_keys = set()
                self._modified_keys.add(name)
        super().__setattr__(name, value)

    def _mark_persisted(self, keys: Iterable[str]) -> None:
        """Mark the instance as persisted and record deep-copied original attribute values for dirty checking."""
        self._exists = True
        self._original = {
            k: copy.deepcopy(getattr(self, k))
            for k in keys
            if k in self.__fields__ and hasattr(self, k)
        }
        if hasattr(self, "_modified_keys"):
            self._modified_keys.clear()

    def is_dirty(self, *attributes: str) -> bool:
        """Check if the model or specified attributes have changed since being persisted."""
        if not self._exists:
            return bool(self._init_keys or attributes)
        dirty = self.get_dirty()
        if not attributes:
            return bool(dirty)
        return any(attr in dirty for attr in attributes)

    def get_dirty(self) -> dict[str, Any]:
        """Return a mapping of attributes that have changed since being persisted to their current values."""
        if not self._exists:
            return {
                k: getattr(self, k)
                for k in self.__fields__
                if hasattr(self, k) and getattr(self, k) is not None
            }

        dirty: dict[str, Any] = {}
        for name, original in self._original.items():
            if name == self.__primary_key__:
                continue
            if not hasattr(self, name):
                continue
            current_val = getattr(self, name)
            if current_val != original:
                dirty[name] = current_val

        for name in getattr(self, "_modified_keys", ()):
            if name == self.__primary_key__:
                continue
            if hasattr(self, name):
                dirty[name] = getattr(self, name)

        return dirty

    @classmethod
    def _coerce_db_value(cls, field_name: str, value: Any) -> Any:
        """Coerce database values such as JSON strings back to typed Python structures if needed."""
        if field_name in getattr(cls, "__vector_fields__", {}):
            if value is None:
                return None
            if isinstance(value, str):
                clean_s = value.strip("[] \t\n\r")
                if not clean_s:
                    empty: list[float] = []
                    return empty
                try:
                    return [float(x.strip()) for x in clean_s.split(",") if x.strip()]
                except (ValueError, TypeError):
                    return value
            if isinstance(value, (list, tuple)):
                return [float(x) for x in value]
            return value

        if isinstance(value, str) and field_name in cls.__fields__:
            hint = cls.__fields__[field_name]
            origin = get_origin(hint) or hint
            is_json_type = (
                origin in (dict, list)
                or (
                    isinstance(hint, str)
                    and hint.startswith(("dict", "list"))
                )
            )
            if is_json_type:
                try:
                    return json.loads(value)
                except (ValueError, TypeError):
                    return value
        return value

    @classmethod
    def _persistable(cls, value: Any, field_name: str | None = None) -> Any:
        if isinstance(value, Model):
            return value.get_primary_key()
        vector_fields = getattr(cls, "__vector_fields__", {})
        is_vector = (
            field_name in vector_fields
            if field_name is not None
            else bool(vector_fields)
        )
        if (
            is_vector
            and isinstance(value, list)
            and value
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in value)
        ):
            return f"[{','.join(str(float(x)) for x in value)}]"
        if isinstance(value, (dict, list)):
            return json.dumps(value)
        return value

    @classmethod
    def query(cls) -> ModelQueryBuilder[Self]:
        """Return a new query builder for this model."""
        return ModelQueryBuilder(cls)

    @overload
    @classmethod
    def factory(
        cls,
        count: None = None,
        state: Mapping[str, Any]
        | BaseSchema
        | FactorySequence
        | Callable[..., Mapping[str, Any]]
        | None = None,
    ) -> Factory[Self]: ...

    @overload
    @classmethod
    def factory(
        cls,
        count: int,
        state: Mapping[str, Any]
        | BaseSchema
        | FactorySequence
        | Callable[..., Mapping[str, Any]]
        | None = None,
    ) -> FactoryBatch[Self]: ...

    @classmethod
    def factory(
        cls,
        count: int | None = None,
        state: Mapping[str, Any]
        | BaseSchema
        | FactorySequence
        | Callable[..., Mapping[str, Any]]
        | None = None,
    ) -> Factory[Self] | FactoryBatch[Self]:
        """Return a model factory configured for this Model class."""
        if _factory_resolver is None:
            fac_mod = importlib.import_module("swiftpy.database.factories")
            resolver = getattr(fac_mod, "resolve_factory_for_model", None)
            if callable(resolver):
                _set_factory_resolver(resolver)
        if _factory_resolver is None:
            raise RuntimeError("Model factory resolver is not initialized.")
        factory: Factory[Self] = _factory_resolver(cls)
        if state is not None:
            factory = factory.state(state)
        if count is not None:
            return factory.count(count)
        return factory

    @classmethod
    async def find(cls, id: Any) -> Self | None:
        """Find a model instance by its primary key."""
        if id is None:
            return None
        return await cls.where(cls.__primary_key__, id).first()

    @classmethod
    async def find_or_fail(cls, id: Any) -> Self:
        """Find a model instance by its primary key or raise ModelNotFoundError."""
        if id is None:
            raise ValueError("Primary key lookup value cannot be None.")
        instance = await cls.find(id)
        if instance is None:
            raise ModelNotFoundError(model=cls, primary_key=id)
        return instance

    @classmethod
    async def first(cls) -> Self | None:
        """Fetch the first record matching the query, or None."""
        return await cls.query().first()

    @classmethod
    async def first_or_fail(cls) -> Self:
        """Fetch the first record or raise ModelNotFoundError if not found."""
        return await cls.query().first_or_fail()

    @classmethod
    async def count(cls, column: str = "*") -> int:
        """Count the records matching the model query."""
        return await cls.query().count(column)

    @classmethod
    async def exists(cls) -> bool:
        """Check if any records match the model query."""
        return await cls.query().exists()

    @classmethod
    async def sum(cls, column: str) -> Any:
        return await cls.query().sum(column)

    @classmethod
    async def avg(cls, column: str) -> Any:
        return await cls.query().avg(column)

    @classmethod
    async def min(cls, column: str) -> Any:
        return await cls.query().min(column)

    @classmethod
    async def max(cls, column: str) -> Any:
        return await cls.query().max(column)

    @classmethod
    def select(cls, *columns: str) -> ModelQueryBuilder[Self]:
        return cls.query().select(*columns)

    @classmethod
    def select_raw(
        cls, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[Self]:
        return cls.query().select_raw(sql, bindings)

    @classmethod
    def distinct(cls, *columns: str) -> ModelQueryBuilder[Self]:
        return cls.query().distinct(*columns)

    @classmethod
    def shared_lock(cls) -> ModelQueryBuilder[Self]:
        """Lock matching rows for sharing inside a transaction."""
        return cls.query().shared_lock()

    @classmethod
    def lock_for_update(cls) -> ModelQueryBuilder[Self]:
        """Lock matching rows for update inside a transaction."""
        return cls.query().lock_for_update()

    @overload
    @classmethod
    def where(
        cls,
        column: Callable[[ModelQueryBuilder[Self]], Any],
        /,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]: ...

    @overload
    @classmethod
    def where(
        cls,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]: ...

    @classmethod
    def where(
        cls,
        column: str | Callable[[ModelQueryBuilder[Self]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Add a basic where clause or grouped WHERE callback to the query."""
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "where(callback) does not accept operator or value arguments."
                )
            return cls.query().where(column, boolean=boolean)
        if operator_or_value is _MISSING:
            raise TypeError(
                "where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            return cls.query().where(column, operator_or_value, boolean=boolean)
        return cls.query().where(column, operator_or_value, value, boolean=boolean)

    @overload
    @classmethod
    def or_where(
        cls,
        column: Callable[[ModelQueryBuilder[Self]], Any],
        /,
    ) -> ModelQueryBuilder[Self]: ...

    @overload
    @classmethod
    def or_where(
        cls,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
    ) -> ModelQueryBuilder[Self]: ...

    @classmethod
    def or_where(
        cls,
        column: str | Callable[[ModelQueryBuilder[Self]], Any],
        operator_or_value: Any = _MISSING,
        value: Any = _MISSING,
    ) -> ModelQueryBuilder[Self]:
        """Add an OR WHERE clause or grouped OR WHERE callback to the query."""
        if callable(column):
            if operator_or_value is not _MISSING or value is not _MISSING:
                raise TypeError(
                    "or_where(callback) does not accept operator or value arguments."
                )
            return cls.query().or_where(column)
        if operator_or_value is _MISSING:
            raise TypeError(
                "or_where() missing required positional argument: 'operator_or_value'."
            )
        if value is _MISSING:
            return cls.query().or_where(column, operator_or_value)
        return cls.query().or_where(column, operator_or_value, value)

    @classmethod
    def where_column(
        cls, first: str, operator: str, second: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        """Compare two columns in the model query."""
        return cls.query().where_column(first, operator, second, boolean=boolean)

    @classmethod
    def or_where_column(
        cls, first: str, operator: str, second: str
    ) -> ModelQueryBuilder[Self]:
        """Add an OR comparison between two columns."""
        return cls.query().or_where_column(first, operator, second)

    @classmethod
    def where_exists(
        cls,
        query: ModelQueryBuilder[Any] | QueryBuilder,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Filter model rows by a query's existence."""
        return cls.query().where_exists(query, boolean=boolean)

    @classmethod
    def where_not_exists(
        cls,
        query: ModelQueryBuilder[Any] | QueryBuilder,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Filter model rows by a query's non-existence."""
        return cls.query().where_not_exists(query, boolean=boolean)

    @classmethod
    def or_where_exists(
        cls, query: ModelQueryBuilder[Any] | QueryBuilder
    ) -> ModelQueryBuilder[Self]:
        """Add an OR query-existence filter."""
        return cls.query().or_where_exists(query)

    @classmethod
    def or_where_not_exists(
        cls, query: ModelQueryBuilder[Any] | QueryBuilder
    ) -> ModelQueryBuilder[Self]:
        """Add an OR query-non-existence filter."""
        return cls.query().or_where_not_exists(query)

    @classmethod
    def where_any(
        cls,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Match any of the listed columns."""
        if value is _MISSING:
            return cls.query().where_any(columns, operator_or_value, boolean=boolean)
        return cls.query().where_any(
            columns, operator_or_value, value, boolean=boolean
        )

    @classmethod
    def where_all(
        cls,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Match all of the listed columns."""
        if value is _MISSING:
            return cls.query().where_all(columns, operator_or_value, boolean=boolean)
        return cls.query().where_all(
            columns, operator_or_value, value, boolean=boolean
        )

    @classmethod
    def where_none(
        cls,
        columns: Sequence[str],
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Match none of the listed columns."""
        if value is _MISSING:
            return cls.query().where_none(columns, operator_or_value, boolean=boolean)
        return cls.query().where_none(
            columns, operator_or_value, value, boolean=boolean
        )

    @classmethod
    def or_where_any(
        cls, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[Self]:
        """Add an OR match against any listed column."""
        if value is _MISSING:
            return cls.query().or_where_any(columns, operator_or_value)
        return cls.query().or_where_any(columns, operator_or_value, value)

    @classmethod
    def or_where_all(
        cls, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[Self]:
        """Add an OR match against all listed columns."""
        if value is _MISSING:
            return cls.query().or_where_all(columns, operator_or_value)
        return cls.query().or_where_all(columns, operator_or_value, value)

    @classmethod
    def or_where_none(
        cls, columns: Sequence[str], operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[Self]:
        """Add an OR filter requiring all listed columns to differ."""
        if value is _MISSING:
            return cls.query().or_where_none(columns, operator_or_value)
        return cls.query().or_where_none(columns, operator_or_value, value)

    @classmethod
    def where_past(
        cls, column: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        """Filter values earlier than the current transaction timestamp."""
        return cls.query().where_past(column, boolean=boolean)

    @classmethod
    def where_future(
        cls, column: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        """Filter values later than the current transaction timestamp."""
        return cls.query().where_future(column, boolean=boolean)

    @classmethod
    def or_where_past(cls, column: str) -> ModelQueryBuilder[Self]:
        """Add an OR filter for values earlier than the current timestamp."""
        return cls.query().or_where_past(column)

    @classmethod
    def or_where_future(cls, column: str) -> ModelQueryBuilder[Self]:
        """Add an OR filter for values later than the current timestamp."""
        return cls.query().or_where_future(column)

    @classmethod
    def where_json_contains(
        cls, column: str, value: Any, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        """Filter rows whose JSON value contains the supplied JSON value."""
        return cls.query().where_json_contains(column, value, boolean=boolean)

    @classmethod
    def where_json_doesnt_contain(
        cls, column: str, value: Any, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        """Filter rows whose JSON value does not contain the supplied value."""
        return cls.query().where_json_doesnt_contain(
            column, value, boolean=boolean
        )

    @classmethod
    def where_json_contains_key(
        cls, column: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        """Filter rows where a JSON path exists."""
        return cls.query().where_json_contains_key(column, boolean=boolean)

    @classmethod
    def where_json_doesnt_contain_key(
        cls, column: str, *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        """Filter rows where a JSON path is missing or SQL NULL."""
        return cls.query().where_json_doesnt_contain_key(
            column, boolean=boolean
        )

    @classmethod
    def where_json_length(
        cls,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Compare a JSON array's length with an integer."""
        if value is _MISSING:
            return cls.query().where_json_length(
                column, operator_or_value, boolean=boolean
            )
        return cls.query().where_json_length(
            column, operator_or_value, value, boolean=boolean
        )

    @classmethod
    def or_where_json_contains(
        cls, column: str, value: Any
    ) -> ModelQueryBuilder[Self]:
        """Add an OR JSON containment filter."""
        return cls.query().or_where_json_contains(column, value)

    @classmethod
    def or_where_json_doesnt_contain(
        cls, column: str, value: Any
    ) -> ModelQueryBuilder[Self]:
        """Add an OR JSON non-containment filter."""
        return cls.query().or_where_json_doesnt_contain(column, value)

    @classmethod
    def or_where_json_contains_key(
        cls, column: str
    ) -> ModelQueryBuilder[Self]:
        """Add an OR JSON key-existence filter."""
        return cls.query().or_where_json_contains_key(column)

    @classmethod
    def or_where_json_doesnt_contain_key(
        cls, column: str
    ) -> ModelQueryBuilder[Self]:
        """Add an OR JSON missing-key filter."""
        return cls.query().or_where_json_doesnt_contain_key(column)

    @classmethod
    def or_where_json_length(
        cls, column: str, operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[Self]:
        """Add an OR JSON array-length comparison."""
        if value is _MISSING:
            return cls.query().or_where_json_length(column, operator_or_value)
        return cls.query().or_where_json_length(
            column, operator_or_value, value
        )

    @classmethod
    def where_group(
        cls,
        callback: Callable[[ModelQueryBuilder[Self]], Any],
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Add a nested WHERE group with explicit parentheses to the query."""
        return cls.query().where_group(callback, boolean=boolean)

    @classmethod
    def or_where_group(
        cls,
        callback: Callable[[ModelQueryBuilder[Self]], Any],
    ) -> ModelQueryBuilder[Self]:
        """Add an OR nested WHERE group with explicit parentheses to the query."""
        return cls.query().or_where_group(callback)

    @classmethod
    def where_in(
        cls,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[Self]:
        """Add a WHERE IN clause to the query."""
        return cls.query().where_in(column, values)

    @classmethod
    def or_where_in(
        cls,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[Self]:
        """Add an OR WHERE IN clause to the query."""
        return cls.query().or_where_in(column, values)

    @classmethod
    def where_not_in(
        cls,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[Self]:
        """Add a WHERE NOT IN clause to the query."""
        return cls.query().where_not_in(column, values)

    @classmethod
    def or_where_not_in(
        cls,
        column: str,
        values: Sequence[Any] | QueryBuilder | ModelQueryBuilder[Any],
    ) -> ModelQueryBuilder[Self]:
        """Add an OR WHERE NOT IN clause to the query."""
        return cls.query().or_where_not_in(column, values)

    @classmethod
    def where_like(
        cls,
        column: str,
        value: str,
        *,
        case_insensitive: bool = False,
        match: str = "contains",
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        return cls.query().where_like(
            column,
            value,
            case_insensitive=case_insensitive,
            match=match,
            boolean=boolean,
        )

    @classmethod
    def or_where_like(
        cls,
        column: str,
        value: str,
        *,
        case_insensitive: bool = False,
        match: str = "contains",
    ) -> ModelQueryBuilder[Self]:
        return cls.query().or_where_like(
            column, value, case_insensitive=case_insensitive, match=match
        )

    @classmethod
    def where_ilike(
        cls,
        column: str,
        value: str,
        *,
        match: str = "contains",
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        return cls.query().where_ilike(column, value, match=match, boolean=boolean)

    @classmethod
    def or_where_ilike(
        cls,
        column: str,
        value: str,
        *,
        match: str = "contains",
    ) -> ModelQueryBuilder[Self]:
        return cls.query().or_where_ilike(column, value, match=match)

    @classmethod
    def where_between(
        cls, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        return cls.query().where_between(column, values, boolean=boolean)

    @classmethod
    def where_not_between(
        cls, column: str, values: Sequence[Any], *, boolean: str = "AND"
    ) -> ModelQueryBuilder[Self]:
        return cls.query().where_not_between(column, values, boolean=boolean)

    @classmethod
    def or_where_between(
        cls, column: str, values: Sequence[Any]
    ) -> ModelQueryBuilder[Self]:
        return cls.query().or_where_between(column, values)

    @classmethod
    def or_where_not_between(
        cls, column: str, values: Sequence[Any]
    ) -> ModelQueryBuilder[Self]:
        return cls.query().or_where_not_between(column, values)

    @classmethod
    def where_null(cls, column: str) -> ModelQueryBuilder[Self]:
        """Add a where null clause to the query."""
        return cls.query().where_null(column)

    @classmethod
    def or_where_null(cls, column: str) -> ModelQueryBuilder[Self]:
        """Add an OR where null clause to the query."""
        return cls.query().or_where_null(column)

    @classmethod
    def where_not_null(cls, column: str) -> ModelQueryBuilder[Self]:
        """Add a where not null clause to the query."""
        return cls.query().where_not_null(column)

    @classmethod
    def or_where_not_null(cls, column: str) -> ModelQueryBuilder[Self]:
        """Add an OR where not null clause to the query."""
        return cls.query().or_where_not_null(column)

    @classmethod
    def where_raw(
        cls, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[Self]:
        """Add a raw SQL where clause."""
        return cls.query().where_raw(sql, bindings)

    @classmethod
    def or_where_raw(
        cls, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[Self]:
        """Add an OR raw SQL where clause."""
        return cls.query().or_where_raw(sql, bindings)

    @classmethod
    def latest(cls, column: str = "created_at") -> ModelQueryBuilder[Self]:
        """Order records descending by the specified column (default: created_at)."""
        return cls.query().latest(column)

    @classmethod
    def oldest(cls, column: str = "created_at") -> ModelQueryBuilder[Self]:
        """Order records ascending by the specified column (default: created_at)."""
        return cls.query().oldest(column)

    @classmethod
    def in_random_order(cls) -> ModelQueryBuilder[Self]:
        """Order records randomly using PostgreSQL RANDOM()."""
        return cls.query().in_random_order()

    @classmethod
    def when(
        cls,
        condition: Any,
        callback: Callable[[ModelQueryBuilder[Self], Any], Any],
        default: Callable[[ModelQueryBuilder[Self], Any], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        return cls.query().when(condition, callback, default)

    @classmethod
    def unless(
        cls,
        condition: Any,
        callback: Callable[[ModelQueryBuilder[Self], Any], Any],
        default: Callable[[ModelQueryBuilder[Self], Any], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        return cls.query().unless(condition, callback, default)

    @classmethod
    async def value(cls, column: str) -> Any | None:
        return await cls.query().value(column)

    @overload
    @classmethod
    async def pluck(cls, column: str, key: None = None) -> list[Any]: ...

    @overload
    @classmethod
    async def pluck(cls, column: str, key: str) -> dict[Any, Any]: ...

    @classmethod
    async def pluck(
        cls, column: str, key: str | None = None
    ) -> list[Any] | dict[Any, Any]:
        return await cls.query().pluck(column, key=key)

    @classmethod
    async def chunk(
        cls,
        count: int,
        callback: Callable[[list[Self]], Awaitable[bool | None] | bool | None],
    ) -> bool:
        return await cls.query().chunk(count, callback)

    @classmethod
    async def chunk_by_id(
        cls,
        count: int,
        callback: Callable[[list[Self]], Awaitable[bool | None] | bool | None],
        column: str | None = None,
    ) -> bool:
        return await cls.query().chunk_by_id(count, callback, column=column)

    @classmethod
    def join(
        cls,
        table: str,
        first: str,
        operator: str,
        second: str,
        type_: str = "INNER",
    ) -> ModelQueryBuilder[Self]:
        return cls.query().join(table, first, operator, second, type_=type_)

    @classmethod
    def left_join(
        cls, table: str, first: str, operator: str, second: str
    ) -> ModelQueryBuilder[Self]:
        return cls.query().left_join(table, first, operator, second)

    @classmethod
    def right_join(
        cls, table: str, first: str, operator: str, second: str
    ) -> ModelQueryBuilder[Self]:
        return cls.query().right_join(table, first, operator, second)

    @classmethod
    async def first_or_create(
        cls,
        attributes: Mapping[str, Any],
        values: Mapping[str, Any] | BaseSchema | None = None,
    ) -> Self:
        """Find the first matching record by attributes, or create it if not found."""
        query = cls.query()
        for k, v in attributes.items():
            query = query.where(k, v)
        instance = await query.first()
        if instance is not None:
            return instance

        creation_data = dict(attributes)
        if values is not None:
            creation_data.update(cls._extract_create_mapping((values,), {}))
        return await cls.create(creation_data)

    @classmethod
    async def update_or_create(
        cls,
        attributes: Mapping[str, Any],
        values: Mapping[str, Any] | BaseSchema,
    ) -> Self:
        """Find the first matching record and update it with values, or create it if not found."""
        query = cls.query()
        for k, v in attributes.items():
            query = query.where(k, v)
        instance = await query.first()
        if instance is not None:
            update_data = cls._extract_update_mapping(values, {})
            instance.fill(**update_data)
            await instance.save()
            return instance

        creation_data = dict(attributes)
        creation_data.update(cls._extract_create_mapping((values,), {}))
        return await cls.create(creation_data)

    @classmethod
    async def upsert(
        cls,
        values: Sequence[Mapping[str, Any]],
        unique_by: Sequence[str] | str,
        update_columns: Sequence[str] | None = None,
    ) -> int:
        return await cls.query().upsert(values, unique_by, update_columns=update_columns)

    @classmethod
    def with_(
        cls,
        *relations: str
        | Sequence[str]
        | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> ModelQueryBuilder[Self]:
        """Eager-load relationships, optionally selecting specific columns or applying constraints."""
        return cls.query().with_(*relations)

    @classmethod
    def with_count(
        cls,
        *relations: str | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> ModelQueryBuilder[Self]:
        """Add subquery COUNT(*) columns for the specified relationships."""
        return cls.query().with_count(*relations)

    @classmethod
    def with_exists(
        cls,
        *relations: str | Mapping[str, Callable[[ModelQueryBuilder[Any]], Any] | None],
    ) -> ModelQueryBuilder[Self]:
        """Add subquery EXISTS(...) boolean columns for the specified relationships."""
        return cls.query().with_exists(*relations)

    @classmethod
    def with_sum(
        cls,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add a subquery SUM(column) aggregate for the specified relationship."""
        return cls.query().with_sum(relation, column, callback)

    @classmethod
    def with_avg(
        cls,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add a subquery AVG(column) aggregate for the specified relationship."""
        return cls.query().with_avg(relation, column, callback)

    @classmethod
    def with_min(
        cls,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add a subquery MIN(column) aggregate for the specified relationship."""
        return cls.query().with_min(relation, column, callback)

    @classmethod
    def with_max(
        cls,
        relation: str,
        column: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add a subquery MAX(column) aggregate for the specified relationship."""
        return cls.query().with_max(relation, column, callback)

    @classmethod
    def with_where_has(
        cls,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
    ) -> ModelQueryBuilder[Self]:
        """Filter parents by relationship existence/constraints and eager-load the same constraint."""
        return cls.query().with_where_has(relation, callback, operator, count)

    @classmethod
    def has(
        cls,
        relation: str,
        operator: str = ">=",
        count: int = 1,
        *,
        boolean: str = "AND",
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Filter records by the existence or count of a defined relationship."""
        return cls.query().has(
            relation, operator, count, boolean=boolean, callback=callback
        )

    @classmethod
    def or_has(
        cls,
        relation: str,
        operator: str = ">=",
        count: int = 1,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add an OR relationship existence or count condition."""
        return cls.query().or_has(relation, operator, count, callback=callback)

    @classmethod
    def doesnt_have(
        cls,
        relation: str,
        *,
        boolean: str = "AND",
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Filter records that lack any related model on a defined relationship."""
        return cls.query().doesnt_have(relation, boolean=boolean, callback=callback)

    @classmethod
    def or_doesnt_have(
        cls,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add an OR condition filtering records lacking a defined relationship."""
        return cls.query().or_doesnt_have(relation, callback=callback)

    @classmethod
    def where_has(
        cls,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Filter records by a relationship constrained with a query callback."""
        return cls.query().where_has(
            relation, callback, operator, count, boolean=boolean
        )

    @classmethod
    def or_where_has(
        cls,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        operator: str = ">=",
        count: int = 1,
    ) -> ModelQueryBuilder[Self]:
        """Add an OR constrained relationship existence condition."""
        return cls.query().or_where_has(relation, callback, operator, count)

    @classmethod
    def where_doesnt_have(
        cls,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Filter records lacking related models matching a query callback."""
        return cls.query().where_doesnt_have(relation, callback, boolean=boolean)

    @classmethod
    def or_where_doesnt_have(
        cls,
        relation: str,
        callback: Callable[[ModelQueryBuilder[Any]], Any] | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add an OR negated constrained relationship existence condition."""
        return cls.query().or_where_doesnt_have(relation, callback)

    @classmethod
    def where_attached_to(
        cls,
        model_or_models: Model | Sequence[Model],
        relation: str | None = None,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Filter records attached to the given related model or sequence of models."""
        return cls.query().where_attached_to(
            model_or_models, relation, boolean=boolean
        )

    @classmethod
    def or_where_attached_to(
        cls,
        model_or_models: Model | Sequence[Model],
        relation: str | None = None,
    ) -> ModelQueryBuilder[Self]:
        """Add an OR relationship filter matching records attached to the given model(s)."""
        return cls.query().or_where_attached_to(model_or_models, relation)

    @classmethod
    def where_relation(
        cls,
        relation: str,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        *,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Shorthand for filtering a relationship by a single column condition."""
        return cls.query().where_relation(
            relation, column, operator_or_value, value, boolean=boolean
        )

    @classmethod
    def or_where_relation(
        cls,
        relation: str,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
    ) -> ModelQueryBuilder[Self]:
        """Add an OR shorthand relationship filter for a single column condition."""
        return cls.query().or_where_relation(
            relation, column, operator_or_value, value
        )

    @classmethod
    async def all(cls) -> ModelCollection[Self]:
        """Retrieve all model instances."""
        return await cls.query().get()

    @classmethod
    def limit(cls, value: int) -> ModelQueryBuilder[Self]:
        """Set query result limit."""
        return cls.query().limit(value)

    @classmethod
    def offset(cls, value: int) -> ModelQueryBuilder[Self]:
        """Set query result offset."""
        return cls.query().offset(value)

    @classmethod
    def take(cls, value: int) -> ModelQueryBuilder[Self]:
        """Alias for limit()."""
        return cls.query().take(value)

    @classmethod
    def skip(cls, value: int) -> ModelQueryBuilder[Self]:
        """Alias for offset()."""
        return cls.query().skip(value)

    @classmethod
    def order_by(
        cls, column: str, direction: str = "ASC"
    ) -> ModelQueryBuilder[Self]:
        """Order the model query by a column."""
        return cls.query().order_by(column, direction)

    @classmethod
    def group_by(cls, *columns: str | Sequence[str]) -> ModelQueryBuilder[Self]:
        """Add GROUP BY columns to the query."""
        return cls.query().group_by(*columns)

    @classmethod
    def having(
        cls,
        column: str,
        operator_or_value: Any,
        value: Any = _MISSING,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Add a HAVING condition to the model query."""
        return cls.query().having(column, operator_or_value, value, boolean=boolean)

    @classmethod
    def or_having(
        cls, column: str, operator_or_value: Any, value: Any = _MISSING
    ) -> ModelQueryBuilder[Self]:
        """Add an OR HAVING condition to the model query."""
        return cls.query().or_having(column, operator_or_value, value)

    @classmethod
    def having_raw(
        cls,
        sql: str,
        bindings: Sequence[Any] | None = None,
        boolean: str = "AND",
    ) -> ModelQueryBuilder[Self]:
        """Add a raw HAVING condition to the model query."""
        return cls.query().having_raw(sql, bindings, boolean=boolean)

    @classmethod
    def or_having_raw(
        cls, sql: str, bindings: Sequence[Any] | None = None
    ) -> ModelQueryBuilder[Self]:
        """Add an OR raw HAVING condition to the model query."""
        return cls.query().or_having_raw(sql, bindings)

    @classmethod
    async def paginate(
        cls, per_page: int = 15, page: int = 1
    ) -> Paginator[Self]:
        """Execute length-aware pagination on the model."""
        return await cls.query().paginate(per_page=per_page, page=page)

    @classmethod
    async def simple_paginate(
        cls, per_page: int = 15, page: int = 1
    ) -> SimplePaginator[Self]:
        """Execute lightweight pagination on the model without total count."""
        return await cls.query().simple_paginate(per_page=per_page, page=page)

    @classmethod
    async def _dispatch_lifecycle_event(
        cls,
        event_suffix: str,
        instance: Model,
        *,
        is_after_event: bool = False,
    ) -> None:
        """
        Dispatch a model lifecycle event.

        - Before events (is_after_event=False) execute inline immediately. If any listener raises,
          the operation is aborted and the exception propagates.
        - After events (is_after_event=True) are deferred to transaction commit via on_commit if
          inside an active transaction. By default (strict_events=False), listener exceptions do
          not fail an already committed database write.
        """
        event_name = f"{snake_case(cls.__name__)}.{event_suffix}"

        async def _do_dispatch() -> None:
            try:
                await EventDispatcher.get_instance().dispatch(event_name, instance)
            except Exception:
                if is_after_event and not getattr(cls, "strict_events", False):
                    logger.exception(
                        "Error executing lifecycle event listener for %s",
                        event_name,
                    )
                else:
                    raise

        if is_after_event:
            active_conn = get_active_connection()
            if active_conn is not None and hasattr(active_conn, "on_commit"):
                active_conn.on_commit(_do_dispatch)
                return

        await _do_dispatch()

    def _build_insert_data(self) -> dict[str, Any]:
        """Build column payload for INSERT, preserving defaults and non-None values."""
        pk_name = self.__primary_key__
        data: dict[str, Any] = {}
        for name in self.__fields__:
            val = getattr(self, name, None)
            if name == pk_name:
                if val is not None:
                    data[name] = self._persistable(val, field_name=name)
            elif name in self._init_keys or val is not None:
                data[name] = self._persistable(val, field_name=name)
        return data

    def _apply_returning_row(
        self, row: dict[str, Any], insert_keys: Iterable[str]
    ) -> None:
        """Apply RETURNING * columns onto the model and record persisted state."""
        cls = self.__class__
        for col, val in row.items():
            if col in cls.__fields__:
                setattr(self, col, cls._coerce_db_value(col, val))
            elif col == cls.__primary_key__:
                setattr(self, col, val)
        self._mark_persisted([*insert_keys, *row.keys()])

    @staticmethod
    def _extract_create_mapping(
        args: tuple[Mapping[str, Any] | BaseSchema, ...],
        kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        """Normalize positional mapping or BaseSchema payload and keyword arguments."""
        data: dict[str, Any] = {}
        if args:
            if len(args) > 1:
                raise TypeError(
                    f"create() accepts at most 1 positional payload argument, got {len(args)}."
                )
            first = args[0]
            if _is_schema_instance(first):
                data.update(first.to_dict())
            elif isinstance(first, Mapping):
                data.update(first)
            else:
                raise TypeError(
                    f"create() expects a mapping or BaseSchema payload, got {type(first).__name__}."
                )
        data.update(kwargs)
        return data

    @staticmethod
    def _extract_explicit_create_keys(
        args: tuple[Mapping[str, Any] | BaseSchema, ...],
        kwargs: dict[str, Any],
    ) -> set[str]:
        """Return attribute keys explicitly provided by the caller (excluding unset schema defaults)."""
        explicit: set[str] = set(kwargs.keys())
        if args:
            first = args[0]
            if _is_schema_instance(first):
                explicit.update(first.to_dict(exclude_unset=True).keys())
            elif isinstance(first, Mapping):
                explicit.update(first.keys())
        return explicit

    @classmethod
    async def create(
        cls, *args: Mapping[str, Any] | BaseSchema, **kwargs: Any
    ) -> Self:
        """Create and persist a new model instance, validating mass assignment rules."""
        data = cls._extract_create_mapping(args, kwargs)

        instance = cls()
        instance.fill(**data)

        await cls._dispatch_lifecycle_event("creating", instance, is_after_event=False)

        insert_data = instance._build_insert_data()
        row = await cls.query().insert_returning(
            insert_data, allow_default_values=True
        )
        instance._apply_returning_row(row, insert_data.keys())

        await cls._dispatch_lifecycle_event("created", instance, is_after_event=True)
        return instance

    @classmethod
    async def force_create(
        cls, *args: Mapping[str, Any] | BaseSchema, **kwargs: Any
    ) -> Self:
        """Create and persist a new model instance, bypassing fillable/guarded checks for trusted code."""
        data = cls._extract_create_mapping(args, kwargs)

        instance = cls()
        instance.force_fill(**data)

        await cls._dispatch_lifecycle_event("creating", instance, is_after_event=False)

        insert_data = instance._build_insert_data()
        row = await cls.query().insert_returning(
            insert_data, allow_default_values=True
        )
        instance._apply_returning_row(row, insert_data.keys())

        await cls._dispatch_lifecycle_event("created", instance, is_after_event=True)
        return instance

    async def save(self) -> None:
        """Save the current model instance, writing only changed attributes on update."""
        pk_name = self.__primary_key__
        pk = getattr(self, pk_name, None)

        if self._exists:
            if pk is None:
                raise PrimaryKeyError(
                    f"Cannot save existing {self.__class__.__name__} without primary key '{pk_name}'."
                )

            if not any(name != pk_name for name in self.get_dirty()):
                return

            await self.__class__._dispatch_lifecycle_event(
                "updating", self, is_after_event=False
            )

            changed = {
                name: self._persistable(val, field_name=name)
                for name, val in self.get_dirty().items()
                if name != pk_name
            }
            if not changed:
                return

            if "updated_at" in self.__fields__:
                now = datetime.now(UTC)
                changed["updated_at"] = now
                self.updated_at = now

            await self.__class__.query().where(pk_name, pk).update(changed)
            for name in changed:
                self._original[name] = copy.deepcopy(getattr(self, name))
            if hasattr(self, "_modified_keys"):
                self._modified_keys.clear()
            await self.__class__._dispatch_lifecycle_event(
                "updated", self, is_after_event=True
            )
            return

        await self.__class__._dispatch_lifecycle_event(
            "creating", self, is_after_event=False
        )

        data = self._build_insert_data()
        row = await self.__class__.query().insert_returning(
            data, allow_default_values=True
        )
        self._apply_returning_row(row, data.keys())
        await self.__class__._dispatch_lifecycle_event(
            "created", self, is_after_event=True
        )

    @staticmethod
    def _extract_update_mapping(
        data: Mapping[str, Any] | BaseSchema | _UnsetType,
        attributes: dict[str, Any],
    ) -> dict[str, Any]:
        """Normalize positional mapping/BaseSchema and keyword arguments for instance updates."""
        payload: dict[str, Any] = {}
        if not isinstance(data, _UnsetType):
            if _is_schema_instance(data):
                payload.update(data.to_dict(exclude_unset=True))
            elif isinstance(data, Mapping):
                for key, value in data.items():
                    if not isinstance(key, str):
                        raise TypeError(
                            f"update() attribute keys must be str, got {type(key).__name__}."
                        )
                    payload[key] = value
            else:
                raise TypeError(
                    f"update() expects a mapping or BaseSchema of attributes, got {type(data).__name__}."
                )
        payload.update(attributes)
        return payload

    async def _update_with_payload(
        self,
        payload: dict[str, Any],
        *,
        force: bool,
    ) -> Self:
        """Apply attribute updates to a persisted model instance and save changes."""
        pk_name = self.__primary_key__
        pk = getattr(self, pk_name, None)
        if not self._exists or pk is None:
            raise PrimaryKeyError(
                f"Cannot update unsaved {self.__class__.__name__} without primary key '{pk_name}'."
            )
        if force:
            self.force_fill(**payload)
        else:
            self.fill(**payload)
        await self.save()
        return self

    @overload
    async def update(
        self, data: Mapping[str, Any] | BaseSchema, /, **attributes: Any
    ) -> Self: ...

    @overload
    async def update(self, /, **attributes: Any) -> Self: ...

    async def update(
        self,
        data: Mapping[str, Any] | BaseSchema | _UnsetType = _UNSET,
        /,
        **attributes: Any,
    ) -> Self:
        """Mass-assign attributes respecting fillable/guarded rules and save changes."""
        payload = self._extract_update_mapping(data, attributes)
        return await self._update_with_payload(payload, force=False)

    @overload
    async def force_update(
        self, data: Mapping[str, Any] | BaseSchema, /, **attributes: Any
    ) -> Self: ...

    @overload
    async def force_update(self, /, **attributes: Any) -> Self: ...

    async def force_update(
        self,
        data: Mapping[str, Any] | BaseSchema | _UnsetType = _UNSET,
        /,
        **attributes: Any,
    ) -> Self:
        """Mass-assign attributes bypassing fillable/guarded rules and save changes."""
        payload = self._extract_update_mapping(data, attributes)
        return await self._update_with_payload(payload, force=True)

    async def delete(self) -> None:
        """Delete this model instance from the database."""
        pk_name = self.__primary_key__
        pk = getattr(self, pk_name, None)

        if not self._exists or pk is None:
            raise RuntimeError(f"Cannot delete unsaved {self.__class__.__name__}.")

        await self.__class__._dispatch_lifecycle_event(
            "deleting", self, is_after_event=False
        )
        await self.__class__.query().where(pk_name, pk).delete()
        self._exists = False
        await self.__class__._dispatch_lifecycle_event(
            "deleted", self, is_after_event=True
        )

    @staticmethod
    def _collect_loaded_relation_paths(
        model: Model, seen: frozenset[int]
    ) -> list[str]:
        branch_seen = seen | {id(model)}
        paths: list[str] = []
        for rel_name, rel_val in model._loaded_relations.items():
            if rel_name not in model.__relations_config__:
                continue
            nested_models: list[Model] = []
            if isinstance(rel_val, Model):
                if id(rel_val) in branch_seen:
                    continue
                nested_models.append(rel_val)
            elif isinstance(rel_val, list):
                if rel_val and all(
                    isinstance(item, Model) and id(item) in branch_seen
                    for item in rel_val
                ):
                    continue
                for item in rel_val:
                    if isinstance(item, Model) and id(item) not in branch_seen:
                        nested_models.append(item)

            child_subpaths: list[str] = []
            for child in nested_models:
                for sub in Model._collect_loaded_relation_paths(child, branch_seen):
                    if sub not in child_subpaths:
                        child_subpaths.append(sub)

            if child_subpaths:
                for sub in child_subpaths:
                    full_path = f"{rel_name}.{sub}"
                    if full_path not in paths:
                        paths.append(full_path)
            elif rel_name not in paths:
                paths.append(rel_name)
        return paths

    async def refresh(self, *, with_relations: bool = True) -> Self:
        """Reload model attributes and optionally any previously loaded relationships from the database."""
        pk = self.get_primary_key()
        if not self._exists or pk is None:
            raise RuntimeError(f"Cannot refresh unsaved {self.__class__.__name__}.")

        refreshed = await self.__class__.find(pk)
        if refreshed is None:
            raise RuntimeError(
                f"Record for {self.__class__.__name__} with "
                f"{self.__primary_key__}={pk} no longer exists."
            )

        loaded_rel_paths = (
            self._collect_loaded_relation_paths(self, frozenset())
            if with_relations
            else []
        )

        for k, v in refreshed.get_attributes().items():
            setattr(self, k, v)

        self._original = dict(refreshed._original)
        self._init_keys = set(refreshed._init_keys)
        self._modified_keys.clear()
        for extra_key in list(self._extra_attributes):
            if extra_key not in self.__fields__ and extra_key in self.__dict__:
                del self.__dict__[extra_key]
        self._extra_attributes.clear()

        if with_relations:
            for rel_name in list(self._loaded_relations):
                if (
                    rel_name not in self.__relations_config__
                    and rel_name not in self.__fields__
                    and rel_name in self.__dict__
                ):
                    del self.__dict__[rel_name]
            for accessor in list(self._pivots):
                if (
                    accessor not in self.__fields__
                    and accessor not in self.__relations_config__
                    and accessor in self.__dict__
                ):
                    del self.__dict__[accessor]
            self._pivots.clear()
            self._loaded_relations.clear()

            if loaded_rel_paths:
                reloader = self.__class__.query().with_(*loaded_rel_paths)
                await reloader._load_relations([self])

        return self

    async def increment(
        self, column: str, amount: float = 1, extra: Mapping[str, Any] | None = None
    ) -> None:
        """
        Atomically increment a column in the database and refresh this instance.

        LIFECYCLE CONSISTENCY:
        If the database update succeeds but refresh() fails (e.g., due to a temporary
        connection disruption), the database record will contain the updated value while
        the in-memory object remains un-refreshed. Callers can safely re-invoke
        await instance.refresh() to synchronize state once connectivity is restored.
        """
        pk_name = self.__primary_key__
        pk_val = self.get_primary_key()
        if not self._exists or pk_val is None:
            raise PrimaryKeyError(
                f"Cannot increment unsaved or primary-key-less model [{self.__class__.__name__}]."
            )
        await self.__class__.query().where(pk_name, pk_val).increment(column, amount, extra=extra)
        await self.refresh(with_relations=False)

    async def decrement(
        self, column: str, amount: float = 1, extra: Mapping[str, Any] | None = None
    ) -> None:
        """
        Atomically decrement a column in the database and refresh this instance.

        LIFECYCLE CONSISTENCY:
        If the database update succeeds but refresh() fails (e.g., due to a temporary
        connection disruption), the database record will contain the updated value while
        the in-memory object remains un-refreshed. Callers can safely re-invoke
        await instance.refresh() to synchronize state once connectivity is restored.
        """
        pk_name = self.__primary_key__
        pk_val = self.get_primary_key()
        if not self._exists or pk_val is None:
            raise PrimaryKeyError(
                f"Cannot decrement unsaved or primary-key-less model [{self.__class__.__name__}]."
            )
        await self.__class__.query().where(pk_name, pk_val).decrement(column, amount, extra=extra)
        await self.refresh(with_relations=False)

    def get_pivot(self, accessor: str = "pivot") -> Pivot | None:
        """Return the hydrated Pivot container for a BelongsToMany relation, or None."""
        return self._pivots.get(accessor)

    def get_extra(self, name: str, default: Any = None) -> Any:
        """Return a dynamically selected or aggregate attribute (e.g. from with_count()), or default."""
        return self._extra_attributes.get(name, default)

    def get_primary_key(self) -> Any:
        """Return the value of the primary key field."""
        return getattr(self, self.__primary_key__, None)

    def get_attributes(self) -> dict[str, Any]:
        """Return a dictionary of model attributes."""
        attrs: dict[str, Any] = {}
        for f in self.__fields__:
            if hasattr(self, f):
                attrs[f] = getattr(self, f)
        return attrs

    @classmethod
    def _resolve_relation_config(cls, name: str) -> Relation[Any]:
        """Resolve a defined relation on this Model (supporting camelCase/snake_case)."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Relation name must be a non-empty string.")
        clean_name = name.strip()
        relations = cls.__relations_config__
        if clean_name in relations:
            return relations[clean_name]
        snake_name = snake_case(clean_name)
        if snake_name in relations:
            return relations[snake_name]
        for rel_name, rel in relations.items():
            if snake_case(rel_name) == snake_name:
                return rel
        raise ValueError(
            f"Relation '{name}' is not defined on model '{cls.__name__}'."
        )

    def relation_query(
        self, name: str
    ) -> RelationshipQueryBuilder[Any] | SingleRelationshipQueryBuilder[Any]:
        """Return a fresh scoped relationship query builder regardless of eager-load state."""
        rel = self.__class__._resolve_relation_config(name)
        return rel._build_query_builder(self)

    @staticmethod
    def _flatten_field_args(fields: tuple[str | Sequence[str], ...]) -> list[str]:
        flattened: list[str] = []
        for entry in fields:
            if isinstance(entry, str):
                flattened.append(entry)
            elif isinstance(entry, Sequence) and not isinstance(
                entry, (bytes, bytearray, memoryview)
            ):
                for item in entry:
                    if not isinstance(item, str):
                        raise TypeError(
                            f"Field name must be a str, got {type(item).__name__}."
                        )
                    flattened.append(item)
            else:
                raise TypeError(
                    f"Field name must be a str or sequence of str, got {type(entry).__name__}."
                )
        return flattened

    def make_visible(self, *fields: str | Sequence[str]) -> Self:
        """Temporarily make specified fields visible in to_dict() serialization."""
        names = self._flatten_field_args(fields)
        self._temp_visible.update(names)
        self._temp_hidden.difference_update(names)
        return self

    def make_hidden(self, *fields: str | Sequence[str]) -> Self:
        """Temporarily hide specified fields from to_dict() serialization."""
        names = self._flatten_field_args(fields)
        self._temp_hidden.update(names)
        self._temp_visible.difference_update(names)
        return self

    def _to_dict_inner(
        self,
        *,
        include_hidden: bool,
        seen: frozenset[int],
        extra_visible: frozenset[str] = frozenset(),
        extra_hidden: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        if include_hidden:
            hidden: set[str] = set(extra_hidden)
        else:
            base_hidden = set(getattr(self, "__hidden__", ()) or ())
            hidden = (base_hidden | self._temp_hidden) - self._temp_visible
            if extra_visible:
                hidden.difference_update(extra_visible)
            if extra_hidden:
                hidden.update(extra_hidden)

        data = {
            k: v for k, v in self.get_attributes().items() if k not in hidden
        }
        for k, v in getattr(self, "_extra_attributes", {}).items():
            if k not in hidden:
                data[k] = v
        for accessor, pivot in getattr(self, "_pivots", {}).items():
            if (
                accessor not in hidden
                and accessor not in self.__fields__
                and accessor not in self.__relations_config__
            ):
                data[accessor] = (
                    pivot.to_dict() if hasattr(pivot, "to_dict") else pivot
                )

        branch_seen = seen | {id(self)}
        for rel_name, rel_value in self._loaded_relations.items():
            if rel_name in hidden:
                continue
            if isinstance(rel_value, list):
                serialized_list: list[Any] = []
                for item in rel_value:
                    if isinstance(item, Model):
                        if id(item) in branch_seen:
                            continue
                        serialized_list.append(
                            item._to_dict_inner(
                                include_hidden=include_hidden, seen=branch_seen
                            )
                        )
                    else:
                        serialized_list.append(item)
                data[rel_name] = serialized_list
            elif isinstance(rel_value, Model):
                if id(rel_value) in branch_seen:
                    continue
                data[rel_name] = rel_value._to_dict_inner(
                    include_hidden=include_hidden, seen=branch_seen
                )
            else:
                data[rel_name] = rel_value
        return data

    def to_dict(
        self,
        include_hidden: bool = False,
        *,
        visible: str | Sequence[str] | None = None,
        hidden: str | Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Convert the model and its loaded relations to a dictionary, omitting __hidden__ fields.

        Optional per-call ``visible`` and ``hidden`` overrides apply without mutating the instance.
        """
        extra_visible = (
            frozenset(self._flatten_field_args((visible,)))
            if visible is not None
            else frozenset()
        )
        extra_hidden = (
            frozenset(self._flatten_field_args((hidden,)))
            if hidden is not None
            else frozenset()
        )
        return self._to_dict_inner(
            include_hidden=include_hidden,
            seen=frozenset(),
            extra_visible=extra_visible,
            extra_hidden=extra_hidden,
        )

    @overload
    def has_many(
        self,
        related: type[_TRelModel],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> HasMany[_TRelModel]: ...

    @overload
    def has_many(
        self,
        related: str,
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> HasMany[Any]: ...

    def has_many(
        self,
        related: str | type[Model],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> HasMany[Any]:
        """Construct a HasMany relationship instance."""
        if isinstance(related, str):
            rel: HasMany[Any] = HasMany(related, foreign_key, local_key)
        else:
            rel = HasMany(related, foreign_key, local_key)
        rel.owner_cls = self.__class__
        return rel

    @overload
    def belongs_to(
        self,
        related: type[_TRelModel],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> BelongsTo[_TRelModel]: ...

    @overload
    def belongs_to(
        self,
        related: str,
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> BelongsTo[Any]: ...

    def belongs_to(
        self,
        related: str | type[Model],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> BelongsTo[Any]:
        """Construct a BelongsTo relationship instance."""
        if isinstance(related, str):
            rel: BelongsTo[Any] = BelongsTo(related, foreign_key, local_key)
        else:
            rel = BelongsTo(related, foreign_key, local_key)
        rel.owner_cls = self.__class__
        return rel

    @overload
    def has_one(
        self,
        related: type[_TRelModel],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> HasOne[_TRelModel]: ...

    @overload
    def has_one(
        self,
        related: str,
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> HasOne[Any]: ...

    def has_one(
        self,
        related: str | type[Model],
        foreign_key: str | None = None,
        local_key: str | None = None,
    ) -> HasOne[Any]:
        """Construct a HasOne relationship instance."""
        if isinstance(related, str):
            rel: HasOne[Any] = HasOne(related, foreign_key, local_key)
        else:
            rel = HasOne(related, foreign_key, local_key)
        rel.owner_cls = self.__class__
        return rel

    @overload
    def belongs_to_many(
        self,
        related: type[_TRelModel],
        pivot_table: str | None = None,
        foreign_pivot_key: str | None = None,
        related_pivot_key: str | None = None,
        parent_key: str | None = None,
        related_key: str | None = None,
    ) -> BelongsToMany[_TRelModel]: ...

    @overload
    def belongs_to_many(
        self,
        related: str,
        pivot_table: str | None = None,
        foreign_pivot_key: str | None = None,
        related_pivot_key: str | None = None,
        parent_key: str | None = None,
        related_key: str | None = None,
    ) -> BelongsToMany[Any]: ...

    def belongs_to_many(
        self,
        related: str | type[Model],
        pivot_table: str | None = None,
        foreign_pivot_key: str | None = None,
        related_pivot_key: str | None = None,
        parent_key: str | None = None,
        related_key: str | None = None,
    ) -> BelongsToMany[Any]:
        """Construct a BelongsToMany relationship instance."""
        if isinstance(related, str):
            rel: BelongsToMany[Any] = BelongsToMany(
                related,
                pivot_table,
                foreign_pivot_key,
                related_pivot_key,
                parent_key,
                related_key,
            )
        else:
            rel = BelongsToMany(
                related,
                pivot_table,
                foreign_pivot_key,
                related_pivot_key,
                parent_key,
                related_key,
            )
        rel.owner_cls = self.__class__
        return rel

    def __repr__(self) -> str:
        pk = self.get_primary_key()
        return f"<{self.__class__.__name__} {self.__primary_key__}={pk!r}>"

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other) or not isinstance(other, Model):
            return False
        pk = self.get_primary_key()
        other_pk = other.get_primary_key()
        if pk is not None and other_pk is not None:
            return bool(pk == other_pk)
        return self is other

    def __hash__(self) -> int:
        pk = self.get_primary_key()
        if pk is None:
            raise TypeError(
                f"Unsaved {self.__class__.__name__} without primary key is unhashable."
            )
        return hash((self.__class__, pk))


__all__ = [
    "_MODEL_REGISTRY",
    "Field",
    "FieldInfo",
    "MassAssignmentError",
    "Model",
    "ModelQueryBuilder",
    "PrimaryKeyError",
    "restore_model_registry",
    "snapshot_model_registry",
]
