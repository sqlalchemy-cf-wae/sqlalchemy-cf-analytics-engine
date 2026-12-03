"""SQLAlchemy dialect for Cloudflare Workers Analytics Engine."""

from __future__ import annotations

from types import ModuleType
from typing import Any

from sqlalchemy import exc
from sqlalchemy.engine import Connection, default, reflection
from sqlalchemy.engine.url import URL
from sqlalchemy.sql import operators
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.elements import BindParameter, ColumnClause, Label
from sqlalchemy.sql.type_api import TypeEngine

from sqlalchemy_cf_analytics_engine.dbapi import validate_string_literal
from sqlalchemy_cf_analytics_engine.types import get_sqla_type


# Inherit SQLAlchemy's defaults for unsupported compiler operations.
class CloudflareSQLCompiler(SQLCompiler):  # pylint: disable=abstract-method
    """Compile SQLAlchemy expressions for the Analytics Engine SQL API."""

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
