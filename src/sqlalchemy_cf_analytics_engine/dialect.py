"""SQLAlchemy dialect for Cloudflare Workers Analytics Engine."""

from __future__ import annotations

from types import ModuleType
from typing import Any

from sqlalchemy import exc
from sqlalchemy.engine import default
from sqlalchemy.engine.url import URL
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.type_api import TypeEngine

from sqlalchemy_cf_analytics_engine.dbapi import validate_string_literal
from sqlalchemy_cf_analytics_engine.types import get_sqla_type


# Inherit SQLAlchemy's defaults for unsupported compiler operations.
class CloudflareSQLCompiler(SQLCompiler):  # pylint: disable=abstract-method
    """Apply Analytics Engine string restrictions to inlined SQL literals."""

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

    def get_schema_names(self, connection: Any, **kw: Any) -> list[str]:
        return []

    def get_table_names(
        self, connection: Any, schema: str | None = None, **kw: Any
    ) -> list[str]:
        """run ``SHOW TABLES`` and return the dataset names."""
        tables = connection.execute("SHOW TABLES")
        return [row[0] for row in tables]

    def get_view_names(
        self, connection: Any, schema: str | None = None, **kw: Any
    ) -> list[str]:
        return []

    def has_table(
        self, connection: Any, table_name: str, schema: str | None = None, **kw: Any
    ) -> bool:
        return table_name in self.get_table_names(connection, schema, **kw)

    def get_columns(
        self, connection: Any, table_name: str, schema: str | None = None, **kw: Any
    ) -> list[dict[str, Any]]:
        """
        Return the fixed dataset schema: timestamp, _sample_interval,
        index1, blob1-blob20 and double1-double20, typed with types.py.
        """
        columns = [
            ("timestamp", types.DateTime()),
            ("_sample_interval", types.Interval()),
            ("index1", types.String()),
            *[(f"blob{i}", types.String()) for i in range(1, 21)],
            *[(f"double{i}", types.Float()) for i in range(1, 21)],    
        ]

        return [{"name": name, "type": get_sqla_type(wae_type), "nullable": True, "default": None} for name, wae_type in columns]

    def get_pk_constraint(
        self, connection: Any, table_name: str, schema: str | None = None, **kw: Any
    ) -> dict[str, Any]:
        return {"constrained_columns": [], "name": None}

    def get_foreign_keys(
        self, connection: Any, table_name: str, schema: str | None = None, **kw: Any
    ) -> list[dict[str, Any]]:
        return []

    def get_indexes(
        self, connection: Any, table_name: str, schema: str | None = None, **kw: Any
    ) -> list[dict[str, Any]]:
        return []
