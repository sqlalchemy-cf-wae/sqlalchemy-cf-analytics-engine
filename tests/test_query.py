from datetime import datetime

import httpx
import pytest
from sqlalchemy import create_engine, exc, text

import sqlalchemy_cf_analytics_engine as dbapi
from tests.responses import recorded


def test_sqlalchemy_query(monkeypatch):
    def post(url, *, headers, content, timeout):
        assert (
            url
            == "https://api.cloudflare.com/client/v4/accounts/account/analytics_engine/sql"
        )
        assert headers == {"Authorization": "Bearer token"}
        assert content.endswith(b"\nFORMAT JSON")
        assert b";" not in content
        return recorded("time_grain_hour")

    monkeypatch.setattr(httpx.Client, "post", staticmethod(post))
    engine = create_engine("cfwae://account:token@ignored.example")
    with engine.connect() as connection:
        result = connection.execute(
            text(
                "SELECT toStartOfInterval(timestamp, INTERVAL '1' HOUR) AS hour, "
                "SUM(_sample_interval) AS requests FROM api_requests GROUP BY hour;"
            )
        )
        assert list(result.keys()) == ["hour", "requests"]
        assert result.all() == [(datetime.fromisoformat("2026-11-17 21:00:00"), 414)]
        with pytest.raises(exc.NotSupportedError):
            connection.exec_driver_sql("DELETE FROM api_requests")


def test_empty_then_failed_query(monkeypatch):
    responses = iter([recorded("select_zero_rows"), recorded("error_bad_sql")])
    monkeypatch.setattr(httpx.Client, "post", lambda *a, **kw: next(responses))
    cursor = dbapi.connect("account", "token").cursor()
    cursor.execute("SELECT blob1 FROM api_requests LIMIT 0")
    assert cursor.description[0][0] == "blob1"
    assert cursor.fetchall() == []
    with pytest.raises(dbapi.ProgrammingError, match="422"):
        cursor.execute("SELECT bad")
    with pytest.raises(dbapi.InterfaceError):
        cursor.fetchall()


def test_rate_limit_then_success(monkeypatch):
    responses = iter([httpx.Response(429), recorded("show_tables")])
    monkeypatch.setattr(httpx.Client, "post", lambda *a, **kw: next(responses))
    monkeypatch.setattr(
        "sqlalchemy_cf_analytics_engine.dbapi.time.sleep", lambda _: None
    )
    cursor = dbapi.connect("account", "token").cursor()
    assert cursor.execute("SHOW TABLES").fetchone() == ("api_requests",)


def test_group_by_selected_bucket():
    from sqlalchemy import column, func, select

    bucket = func.toStartOfHour(column("timestamp")).label("hour bucket")
    statement = select(bucket, func.count()).group_by(bucket)
    dialect = create_engine("cfwae://account:token@").dialect
    assert str(statement.compile(dialect=dialect)).endswith('GROUP BY "hour bucket"')


def test_count_expressions():
    from sqlalchemy import column, distinct, func, literal_column

    dialect = create_engine("cfwae://account:token@").dialect
    value = column("double1")
    assert str(func.count().compile(dialect=dialect)) == "count()"
    assert str(func.count(literal_column("*")).compile(dialect=dialect)) == "count()"
    assert (
        str(func.count(value).compile(dialect=dialect))
        == "countIf(double1 IS NOT NULL)"
    )
    assert (
        str(func.count(distinct(value)).compile(dialect=dialect))
        == "count(DISTINCT double1)"
    )
    assert (
        str(func.sum(column("_sample_interval")).compile(dialect=dialect))
        == "sum(_sample_interval)"
    )


def test_count_text_arguments():
    from sqlalchemy import func, literal_column
    from sqlalchemy.sql.functions import Function

    dialect = create_engine("cfwae://account:token@").dialect
    for argument in (text, literal_column):
        assert str(func.count(argument("*")).compile(dialect=dialect)) == "count()"
        assert (
            str(func.count(argument("blob1")).compile(dialect=dialect))
            == "countIf(blob1 IS NOT NULL)"
        )
        assert (
            str(func.count(argument("DISTINCT blob1")).compile(dialect=dialect))
            == "count(DISTINCT blob1)"
        )
    assert str(Function("count").compile(dialect=dialect)) == "count()"
    assert (
        str(Function("count", text("blob1"), text("blob2")).compile(dialect=dialect))
        == "count(blob1, blob2)"
    )


@pytest.mark.parametrize(
    ("expression", "label", "expected"),
    [
        ("COUNT(*)", None, "COUNT()"),
        (
            "if(blob1 = 'COUNT(*)', count ( * ), 0) * CoUnT(/* COUNT(*) */*)",
            None,
            "if(blob1 = 'COUNT(*)', count (  ), 0) * CoUnT(/* COUNT(*) */)",
        ),
        (
            '"COUNT(*)" + ns.count(*) + COUNT() + COUNT(DISTINCT blob1)',
            None,
            '"COUNT(*)" + ns.count(*) + COUNT() + COUNT(DISTINCT blob1)',
        ),
        ("SUM(double1) / COUNT(*)", "ratio", "SUM(double1) / COUNT() AS ratio"),
    ],
)
def test_literal_count_compilation(expression, label, expected):
    from sqlalchemy import literal_column, select

    field = literal_column(expression)
    statement = select(field.label(label) if label else field)
    dialect = create_engine("cfwae://account:token@").dialect
    assert str(statement.compile(dialect=dialect)) == f"SELECT {expected}"
