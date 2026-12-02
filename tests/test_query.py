from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import bindparam, create_engine, exc, literal, select, text

import sqlalchemy_cf_analytics_engine as dbapi


def recorded(name):
    path = Path(__file__).parent / "fixtures" / "responses" / f"{name}.txt"
    body, status = path.read_text().rsplit("\nHTTP ", 1)
    return httpx.Response(int(status), content=body)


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

    monkeypatch.setattr(httpx, "post", post)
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
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: next(responses))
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
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: next(responses))
    monkeypatch.setattr(
        "sqlalchemy_cf_analytics_engine.dbapi.time.sleep", lambda _: None
    )
    cursor = dbapi.connect("account", "token").cursor()
    assert cursor.execute("SHOW TABLES").fetchone() == ("api_requests",)


def test_sqlalchemy_bound_parameters(monkeypatch):
    def post(url, *, content, **kwargs):
        assert content == (
            b"SELECT blob1 FROM api_requests WHERE blob1 LIKE '50%; off' "
            b"AND blob2 LIKE '%sale%' LIMIT 2\nFORMAT JSON"
        )
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx, "post", post)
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
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("unexpected POST"))
    with pytest.raises(dbapi.ProgrammingError):
        dbapi.connect("account", "token").cursor().execute("SELECT %(v)s", params)


def test_dbapi_named_parameters(monkeypatch):
    def post(url, *, content, **kwargs):
        assert content == (
            b"SELECT '%(v)s', 0, NULL, -1.5, '2026-01-02 03:04:05+00:00', 0 "
            b"-- %(ignored)s\nFORMAT JSON"
        )
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx, "post", post)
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

    monkeypatch.setattr(httpx, "post", post)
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


def test_empty_core_in_list(monkeypatch):
    def post(url, *, content, **kwargs):
        assert b" IN (NULL) AND (1 != 1)" in content
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx, "post", post)
    statement = select(literal(1)).where(
        literal(1).in_(bindparam("values", expanding=True))
    )
    with create_engine("cfwae://account:token@").connect() as conn:
        assert conn.execute(statement, {"values": []}).all() == []
