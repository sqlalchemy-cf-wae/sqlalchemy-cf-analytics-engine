"""Cursor fetching, type codes, and connection lifecycle."""

import httpx
import pytest

import sqlalchemy_cf_analytics_engine as dbapi
from tests.responses import recorded


def test_fetch_sizes_and_uint8(monkeypatch):
    monkeypatch.setattr(
        httpx.Client, "post", lambda *a, **kw: recorded("leading_comment")
    )
    connection = dbapi.connect("account", "token")
    cursor = connection.cursor().execute("SELECT 1 AS one")
    assert cursor.description[0][1] == dbapi.NUMBER
    assert cursor.fetchmany(0) == []
    with pytest.raises(dbapi.ProgrammingError):
        cursor.fetchmany(-1)
    assert cursor.fetchmany() == [(1,)]
    assert cursor.fetchone() is None
    connection.close()


def test_connection_reuses_and_closes_client(monkeypatch):
    clients = []

    def post(client, *args, **kwargs):
        clients.append(client)
        return recorded("show_tables")

    monkeypatch.setattr(httpx.Client, "post", post)
    connection = dbapi.connect("account", "token")
    for _ in range(2):
        cursor = connection.cursor().execute("SHOW TABLES")
        cursor.close()
        with pytest.raises(dbapi.InterfaceError):
            cursor.fetchone()
    assert clients[0] is clients[1]
    with pytest.raises(dbapi.NotSupportedError):
        connection.cursor().executemany("SELECT 1", [])
    connection.close()
    assert clients[0].is_closed
    for operation in (connection.commit, connection.rollback):
        with pytest.raises(dbapi.InterfaceError):
            operation()


def test_fetch_before_execute_is_an_interface_error() -> None:
    cursor = dbapi.connect("account", "token").cursor()
    with pytest.raises(dbapi.InterfaceError):
        cursor.fetchall()


def test_cursor_after_close_is_an_interface_error() -> None:
    connection = dbapi.connect("account", "token")
    connection.close()
    with pytest.raises(dbapi.InterfaceError):
        connection.cursor()
