"""SQLAlchemy dialect for Cloudflare Workers Analytics Engine."""

from __future__ import annotations

import re
from types import ModuleType
from typing import Any

from sqlalchemy import String, Unicode, exc, func
from sqlalchemy.engine import Connection, default, reflection
from sqlalchemy.engine.url import URL
from sqlalchemy.sql import operators
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.elements import (
    BindParameter,
    Cast,
    ColumnClause,
    Label,
    TextClause,
    UnaryExpression,
)
from sqlalchemy.sql.functions import Function
from sqlalchemy.sql.selectable import TableClause
from sqlalchemy.sql.type_api import TypeEngine
from sqlglot.tokens import TokenType

from sqlalchemy_cf_analytics_engine.dbapi import validate_string_literal
from sqlalchemy_cf_analytics_engine.sqlglot import WorkersAnalyticsEngine
from sqlalchemy_cf_analytics_engine.types import get_sqla_type


# Inherit SQLAlchemy's defaults for unsupported compiler operations.
class CloudflareSQLCompiler(SQLCompiler):  # pylint: disable=abstract-method
    """Compile SQLAlchemy expressions for the Analytics Engine SQL API."""

    def visit_count_func(self, expression: Function[Any], **kw: Any) -> str:
        """Count rows or non-null values with the corresponding WAE aggregate."""
        if len(expression.clauses) == 1:
            (argument,) = expression.clauses
            if isinstance(argument, TextClause) or (
                isinstance(argument, ColumnClause) and argument.is_literal
            ):
                # Opaque SQL can contain DISTINCT or other aggregate syntax.
                raw = (
                    argument.text if isinstance(argument, TextClause) else argument.name
                )
                token = raw.strip()
                if token == "*":
                    return "count()"
                if token.isidentifier():
                    return f"countIf({token} IS NOT NULL)"
            elif not (
                isinstance(argument, UnaryExpression)
                and argument.operator is operators.distinct_op
            ):
                return self.process(func.countIf(argument.is_not(None)), **kw)
        return "count" + self.function_argspec(expression, **kw)

    def group_by_clause(self, select, **kw):
        """Use selected labels for WAE's column-name-only grouping syntax."""
        terms = []
        for key in select._group_by_clauses:
            if isinstance(key, Label) and any(
                key is col for col in select.selected_columns
            ):
                terms.append(self.process(key, render_label_as_label=key, **kw))
            else:
                terms.append(self.process(key, **kw))
        return " GROUP BY " + ", ".join(terms) if terms else ""

    def translate_select_structure(self, select, **kw):
        """Group a single physical column to obtain its distinct values."""
        if (
            self.stack
            or not select._distinct
            or select._distinct_on
            or len(select._raw_columns) != 1
            or select._group_by_clauses
            or select._having_criteria
            or select._order_by_clauses
        ):
            return select
        field = select._raw_columns[0]
        column = field.element if isinstance(field, Label) else field
        if not isinstance(column, ColumnClause) or column.is_literal:
            return select
        sources = select.get_final_froms()
        if len(sources) != 1 or not isinstance(sources[0], TableClause):
            return select
        grouped = select.group_by(field)
        grouped._distinct = False
        return grouped._annotate({"cfwae_filter_column": column})

    def _filter_search_haystack(self, expression, **kw):
        if (
            not self.stack
            or not isinstance(expression, Function)
            or expression.name != "lower"
            or expression.packagenames
            or len(expression.clauses) != 1
        ):
            return None
        (arg,) = expression.clauses
        column = arg
        if isinstance(arg, Cast):
            if (
                type(arg.type) is not String
                or arg.type.length is not None
                or arg.type.collation
            ):
                return None
            column = arg.clause
        if isinstance(column, Label):
            column = column.element
        select = self.stack[-1]["selectable"]
        if column is not select._annotations.get("cfwae_filter_column"):
            return None
        value = self.process(column, **kw)
        # WAE's format() renders numeric and timestamp values for text search.
        if isinstance(arg, Cast):
            value = f"format('{{}}', {value})"
        return f"lower({value})"

    def visit_contains_op_binary(self, binary, operator, **kw):
        # Only inline patterns are fixed. A runtime bind could supply a wildcard.
        rhs = binary.right
        if (
            kw.get("literal_binds")
            and binary.modifiers.get("escape") == "/"
            and isinstance(rhs, BindParameter)
            and type(rhs.type) in (String, Unicode)
            and type(rhs.value) is str
            and re.fullmatch(r"(?:[^/%_]|/[/_%])*", rhs.value)
        ):
            haystack = self._filter_search_haystack(binary.left, **kw)
            if haystack is not None:
                needle = re.sub(r"/([/%_])", r"\1", rhs.value)
                literal = self.render_literal_value(needle, rhs.type)
                return f"POSITION({literal} IN {haystack}) > 0"
        return super().visit_contains_op_binary(binary, operator, **kw)

    def escape_literal_column(self, text: str) -> str:
        if "*" in text and "count" in text.lower():
            tokens = WorkersAnalyticsEngine().tokenize(text)
            # Remove only the wildcard, retaining comments and original spelling.
            parts = []
            start = 0
            for i, (name, left, star, right) in enumerate(
                zip(tokens, tokens[1:], tokens[2:], tokens[3:])
            ):
                if (
                    name.token_type == TokenType.VAR
                    and name.text.lower() == "count"
                    and (i == 0 or tokens[i - 1].token_type != TokenType.DOT)
                    and left.token_type == TokenType.L_PAREN
                    and star.token_type == TokenType.STAR
                    and right.token_type == TokenType.R_PAREN
                ):
                    parts.append(text[start : star.start])
                    start = star.end + 1
            text = "".join([*parts, text[start:]])
        return super().escape_literal_column(text)

    def visit_column(self, column: ColumnClause[Any], **kwargs: Any) -> str:
        # WAE accepts bare column names. Keep outer references and references
        # in multi-source queries qualified so their meaning is preserved.
        if self.stack and self.stack[-1].get("asfrom_froms") == {column.table}:
            kwargs["include_table"] = False
        return super().visit_column(column, **kwargs)

    def visit_binary(self, binary, override_operator=None, **kw):
        op = override_operator or binary.operator
        if (
            op in (operators.in_op, operators.not_in_op)
            and isinstance(binary.right, BindParameter)
            and self._expands_membership(binary.right)
        ):
            # The list can be empty on one execution and populated on the next.
            # Let expansion supply the operator along with the list.
            left = self.process(binary.left, **kw)
            # SQLAlchemy encloses an expanding bind in parentheses.
            right = self.process(binary.right, **kw)[1:-1]
            predicate = f"({left} {right})"
            return f"(NOT {predicate})" if op is operators.not_in_op else predicate
        return super().visit_binary(binary, override_operator=override_operator, **kw)

    def _expands_membership(self, parameter):
        # SQLAlchemy applies custom type-level SQL wrappers to each expanded
        # value. Keep its native rendering for those expressions.
        return (
            parameter.expanding
            and parameter.expand_op in (operators.in_op, operators.not_in_op)
            and not parameter.type.dialect_impl(self.dialect)._has_bind_expression
        )

    def _membership_rhs(self, parameter, values, sql):
        if not self._expands_membership(parameter):
            return sql
        # WAE type-checks IN (NULL) even when followed by AND 1=0.
        return f"IN ({sql})" if values else "IS NULL AND 1 = 0"

    def _literal_execute_expanding_parameter(self, name, parameter, values, **kw):
        params, sql = super()._literal_execute_expanding_parameter(
            name, parameter, values, **kw
        )
        if parameter.literal_execute:
            return params, sql  # already rendered by the literal-binds path
        return params, self._membership_rhs(parameter, values, sql)

    def _literal_execute_expanding_parameter_literal_binds(
        self, parameter, values, **kw
    ):
        params, sql = super()._literal_execute_expanding_parameter_literal_binds(
            parameter, values, **kw
        )
        return params, self._membership_rhs(parameter, values, sql)

    def render_literal_value(self, value: Any, type_: TypeEngine[Any]) -> str:
        if isinstance(value, str):
            try:
                validate_string_literal(value)
            except ValueError as error:
                raise exc.CompileError(str(error)) from error
        return super().render_literal_value(value, type_)


class CloudflareAnalyticsEngineDialect(default.DefaultDialect):
    """
    Read-only dialect for ``cfwae://{account_id}:{api_token}@`` URIs.

    Each Analytics Engine dataset is exposed as a table in a single, unnamed
    schema.
    """

    name = "cfwae"
    driver = "httpx"
    statement_compiler = CloudflareSQLCompiler

    supports_statement_cache = True
    supports_alter = False
    supports_sequences = False
    supports_native_boolean = False
    postfetch_lastrowid = False

    @classmethod
    def import_dbapi(cls) -> ModuleType:
        import sqlalchemy_cf_analytics_engine as dbapi

        return dbapi

    def create_connect_args(self, url: URL) -> tuple[list[Any], dict[str, Any]]:
        """
        Turn the URI into ``connect()`` arguments.

        The host is ignored, so the token always goes to Cloudflare's fixed API
        address. Missing credentials are reported by ``connect()``.
        """
        return [], {"account_id": url.username, "api_token": url.password}

    def do_rollback(self, dbapi_connection: Any) -> None:
        """Nothing to roll back: the driver is read-only."""

    def get_schema_names(self, connection: Connection, **kw: Any) -> list[str]:
        return []

    @reflection.cache
    def get_table_names(
        self, connection: Connection, schema: str | None = None, **kw: Any
    ) -> list[str]:
        if schema is not None:
            return []
        return list(connection.exec_driver_sql("SHOW TABLES").scalars())

    def get_view_names(
        self, connection: Connection, schema: str | None = None, **kw: Any
    ) -> list[str]:
        return []

    def has_table(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> bool:
        return table_name in self.get_table_names(connection, schema=schema, **kw)

    def _require_table(
        self, connection: Connection, table_name: str, schema: str | None, **kw: Any
    ) -> None:
        # Even a nonexistent dataset can return column metadata from SELECT *.
        if not self.has_table(connection, table_name, schema, **kw):
            raise exc.NoSuchTableError(
                f"{schema}.{table_name}" if schema else table_name
            )

    @reflection.cache
    def get_columns(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[dict[str, Any]]:
        self._require_table(connection, table_name, schema, **kw)
        identifier = self.identifier_preparer.quote_identifier(table_name)
        with connection.exec_driver_sql(
            f"SELECT * FROM {identifier} LIMIT 0"
        ) as result:
            return [
                {
                    "name": name,
                    "type": get_sqla_type(kind),
                    "nullable": True,
                    "default": None,
                }
                for name, kind, *_ in result.cursor.description
            ]

    def get_pk_constraint(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> dict[str, Any]:
        self._require_table(connection, table_name, schema, **kw)
        return {"constrained_columns": [], "name": None}

    def get_foreign_keys(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[dict[str, Any]]:
        self._require_table(connection, table_name, schema, **kw)
        return []

    def get_indexes(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[dict[str, Any]]:
        self._require_table(connection, table_name, schema, **kw)
        return []

    def get_unique_constraints(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[dict[str, Any]]:
        self._require_table(connection, table_name, schema, **kw)
        return []

    def get_check_constraints(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[dict[str, Any]]:
        self._require_table(connection, table_name, schema, **kw)
        return []
