from datetime import datetime

import httpx
import pytest
from sqlalchemy import (
    DateTime,
    Float,
    String,
    cast,
    column,
    create_engine,
    exc,
    func,
    literal_column,
    select,
    table,
    text,
)


def picker(value, search=None):
    statement = select(value.label("column_values")).select_from(table("api_requests"))
    if search:
        expr = value if isinstance(value.type, String) else cast(value, String())
        statement = statement.where(
            func.lower(expr).contains(search.lower(), autoescape=True).self_group()
        )
    return statement.distinct().where(text("index1 = 'public'")).limit(2)


@pytest.mark.parametrize(
    ("name", "type_", "kind", "search", "predicate", "data", "expected"),
    [
        ("blob1", String(), "String", None, "", ["GET", "POST"], ["GET", "POST"]),
        ("blob1", String(), "String", "gEt", "'get' IN lower(blob1)", ["GET"], ["GET"]),
        (
            "blob2",
            String(),
            "String",
            "/Straße%_//",
            "'/straße%_//' IN lower(blob2)",
            [],
            [],
        ),
        (
            "double1",
            Float(),
            "Float64",
            "20",
            "'20' IN lower(format('{}', double1))",
            [200],
            [200.0],
        ),
        (
            "timestamp",
            DateTime(),
            "DateTime",
            "11-30",
            "'11-30' IN lower(format('{}', timestamp))",
            ["2026-11-30 12:00:00"],
            [datetime.fromisoformat("2026-11-30 12:00:00")],
        ),
    ],
)
def test_filter_values(
    monkeypatch, name, type_, kind, search, predicate, data, expected
):
    def post(url, *, content, **kwargs):
        sql = " ".join(content.decode().split())
        where = f"(POSITION({predicate}) > 0) AND " if predicate else ""
        assert sql == (
            f"SELECT {name} AS column_values FROM api_requests WHERE {where}"
            "index1 = 'public' GROUP BY column_values LIMIT 2 FORMAT JSON"
        )
        return httpx.Response(
            200,
            json={
                "meta": [{"name": "column_values", "type": kind}],
                "data": [{"column_values": v} for v in data],
            },
        )

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    with create_engine("cfwae://account:token@").connect() as connection:
        statement = picker(column(name, type_).label(name), search)
        compiled = statement.compile(connection, compile_kwargs={"literal_binds": True})
        # Restore literal percents before recompiling the SQL as a text clause.
        result = connection.execute(text(str(compiled).replace("%%", "%")))
        assert list(result.keys()) == ["column_values"]
        assert result.scalars().all() == expected


@pytest.mark.parametrize("search", ["O'Brien", "a\\b"])
def test_filter_value_string_restrictions(search):
    dialect = create_engine("cfwae://account:token@").dialect
    with pytest.raises(exc.CompileError, match="apostrophes or backslashes"):
        picker(column("blob1", String), search).compile(
            dialect=dialect, compile_kwargs={"literal_binds": True}
        )


def test_other_distinct_queries_keep_their_semantics():
    t = table("events", column("a"), column("b"))
    a, b = t.c.a, t.c.b
    dialect = create_engine("cfwae://account:token@").dialect
    nested = select(a).distinct().scalar_subquery()
    assert "SELECT DISTINCT" in str(select(nested).compile(dialect=dialect))
    for qry in [
        select(a, b),
        select(a, text("b")),
        select(func.count(a)),
        select(literal_column("*")),
        select(a).group_by(b),
        select(a).having(a > 1),
        select(a).order_by(b),
    ]:
        assert "SELECT DISTINCT" in str(qry.distinct().compile(dialect=dialect))


def test_other_contains_patterns_keep_like_semantics():
    value = column("blob1", String)
    qry = picker(value)
    dialect = create_engine("cfwae://account:token@").dialect
    for predicate in [
        func.lower(value).contains("a%b", escape="/"),
        func.lower(value).contains("a_b", escape="/"),
        func.lower(value).contains("/bad", escape="/"),
        func.lower(column("blob2", String)).contains("ab", autoescape=True),
        func.lower(value, value).contains("ab", autoescape=True),
        func.lower(cast(value, String(2))).contains("ab", autoescape=True),
    ]:
        sql = qry.where(predicate).compile(
            dialect=dialect, compile_kwargs={"literal_binds": True}
        )
        assert "LIKE" in str(sql)
    sql = picker(value, "ab").compile(dialect=dialect)
    assert "LIKE" in str(sql)
