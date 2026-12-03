from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import (
    bindparam,
    column,
    create_engine,
    exc,
    literal,
    select,
    table,
    text,
)

import sqlalchemy_cf_analytics_engine as dbapi
from tests.responses import recorded


def test_sqlalchemy_bound_parameters(monkeypatch):
    def post(url, *, content, **kwargs):
        assert content == (
            b"SELECT blob1 FROM api_requests WHERE blob1 LIKE '50%; off' "
            b"AND blob2 LIKE '%sale%' LIMIT 2\nFORMAT JSON"
        )
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    with create_engine("cfwae://account:token@").connect() as connection:
        connection.execute(
            text(
                "SELECT blob1 FROM api_requests WHERE blob1 LIKE :pattern "
                "AND blob2 LIKE '%sale%' LIMIT :count"
            ),
            {"pattern": "50%; off", "count": 2},
        )


@pytest.mark.parametrize(
    "params",
    [{}, {"v": "O'Brien"}, {"v": "a\\b"}, {"v": float("inf")}, {"v": object()}, (1,)],
)
def test_invalid_binding(params, monkeypatch):
    monkeypatch.setattr(
        httpx.Client, "post", lambda *a, **kw: pytest.fail("unexpected POST")
    )
    with pytest.raises(dbapi.ProgrammingError):
        dbapi.connect("account", "token").cursor().execute("SELECT %(v)s", params)


def test_dbapi_named_parameters(monkeypatch):
    def post(url, *, content, **kwargs):
        assert content == (
            b"SELECT '%(v)s', 0, NULL, -1.5, '2026-01-02 03:04:05+00:00', 0 "
            b"-- %(ignored)s\nFORMAT JSON"
        )
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    dbapi.connect("account", "token").cursor().execute(
        "SELECT '%(v)s', %(v)s, %(empty)s, %(n)s, %(dt)s, %(v)s -- %(ignored)s",
        {
            "v": False,
            "empty": None,
            "n": -1.5,
            "dt": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        },
    )


@pytest.mark.parametrize("value", ["O'Brien", "a\\b"])
def test_invalid_inline_string(value):
    dialect = create_engine("cfwae://account:token@").dialect
    with pytest.raises(exc.CompileError, match="Cloudflare strings"):
        select(literal(value)).compile(
            dialect=dialect, compile_kwargs={"literal_binds": True}
        )


def test_inline_literal_and_expanding_bind(monkeypatch):
    sent = []

    def post(url, *, content, **kwargs):
        sent.append(content.decode())
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    with create_engine("cfwae://account:token@").connect() as conn:
        compiled = select(literal("a;b").label("v")).compile(
            dialect=conn.dialect, compile_kwargs={"literal_binds": True}
        )
        conn.exec_driver_sql(str(compiled))
        statement = text(
            "-- query;\nSELECT blob1 FROM api_requests WHERE blob1 IN :values; /* end; */"
        ).bindparams(bindparam("values", expanding=True))
        conn.execute(statement, {"values": ["GET", "P;OST"]})
        with pytest.raises(exc.NotSupportedError):
            conn.exec_driver_sql("SELECT 'a;b'; /* comment */ SELECT 2")
    assert sent == [
        "SELECT 'a;b' AS v\nFORMAT JSON",
        "-- query;\nSELECT blob1 FROM api_requests WHERE blob1 IN ('GET', 'P;OST') /* end; */\nFORMAT JSON",
    ]


def test_cloudflare_rejects_raw_in_null(monkeypatch):
    def post(url, *, content, **kwargs):
        assert b" IN (NULL) AND (1 != 1)" in content
        return recorded("empty_core_in")

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    with (
        create_engine("cfwae://account:token@").connect() as conn,
        pytest.raises(
            exc.ProgrammingError, match="IN expression types must be consistent"
        ),
    ):
        conn.exec_driver_sql("SELECT 1 WHERE 1 IN (NULL) AND (1 != 1)")


def test_core_dataset_columns(monkeypatch):
    def post(url, *, content, **kwargs):
        assert b"SELECT blob1" in content
        assert b"blob1 IN ('GET', 'POST')" in content
        assert b"FROM api_requests" in content
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    dataset = table("api_requests", column("blob1"))
    statement = select(dataset.c.blob1).where(dataset.c.blob1.in_(["GET", "POST"]))
    with create_engine("cfwae://account:token@").connect() as connection:
        connection.execute(statement)


@pytest.mark.parametrize("negate", [False, True])
def test_empty_and_populated_core_membership(monkeypatch, negate):
    queries = []

    def post(url, *, content, **kwargs):
        queries.append(content.decode())
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    data = table("api_requests", column("blob1"))
    values = bindparam("values", expanding=True)
    predicate = data.c.blob1.not_in(values) if negate else data.c.blob1.in_(values)
    stmt = select(data.c.blob1).where(predicate)
    with create_engine("cfwae://account:token@").connect() as conn:
        for bound in ([], ["GET"], []):
            conn.execute(stmt, {"values": bound})
        inline = str(
            stmt.params(values=[]).compile(
                dialect=conn.dialect, compile_kwargs={"literal_binds": True}
            )
        )
    prefix = "NOT " if negate else ""
    assert prefix + "(blob1 IS NULL AND 1 = 0)" in queries[0]
    assert prefix + "(blob1 IN ('GET'))" in queries[1]
    assert queries[0] == queries[2]
    assert prefix + "(blob1 IS NULL AND 1 = 0)" in inline
