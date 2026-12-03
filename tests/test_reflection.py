import httpx
import pytest
from sqlalchemy import MetaData, Table, create_engine, exc, inspect, select, types

from tests.responses import recorded


@pytest.fixture
def reflection_engine(monkeypatch):
    requests = []

    def post(client, url, *, content, **kwargs):
        requests.append(content)
        if content == b"SHOW TABLES\nFORMAT JSON":
            return recorded("show_tables")
        if b" ".join(content.split()) == (
            b"SELECT blob1 FROM api_requests WHERE blob1 = 'POST' LIMIT 1 FORMAT JSON"
        ):
            return recorded("quoted_identifier")
        assert content == b'SELECT * FROM "api_requests" LIMIT 0\nFORMAT JSON'
        response = recorded("select_all_columns").json()
        return httpx.Response(200, json={**response, "data": [], "rows": 0})

    monkeypatch.setattr(httpx.Client, "post", post)
    engine = create_engine("cfwae://account:token@")
    yield engine, requests
    engine.dispose()


def test_dataset_discovery(reflection_engine):
    engine, requests = reflection_engine
    inspector = inspect(engine)
    assert inspector.get_schema_names() == []
    assert inspector.get_view_names() == []
    assert inspector.get_table_names(schema="other") == []
    assert not inspector.has_table("api_requests", schema="other")
    assert inspector.get_table_names() == [
        "api_requests",
        "cfwae_demo",
        "product_events",
    ]
    assert inspector.has_table("cfwae_demo")
    assert not inspector.has_table("unknown")
    assert len(requests) == 1
    inspector.clear_cache()
    assert inspector.has_table("cfwae_demo")
    assert len(requests) == 2


def test_autoload(reflection_engine):
    engine, requests = reflection_engine
    table = Table("api_requests", MetaData(), autoload_with=engine)
    meta = recorded("select_all_columns").json()["meta"]
    assert list(table.c.keys()) == [column["name"] for column in meta]
    assert isinstance(table.c.timestamp.type, types.DateTime)
    assert isinstance(table.c._sample_interval.type, types.Integer)
    assert isinstance(table.c.double1.type, types.Float)
    assert isinstance(table.c.blob1.type, types.String)
    assert not table.primary_key.columns
    assert not table.foreign_keys
    assert not table.indexes
    assert len(requests) == 2


def test_select_reflected_column(reflection_engine):
    engine, _ = reflection_engine
    with engine.connect() as connection:
        table = Table("api_requests", MetaData(), autoload_with=connection)
        method = table.c.blob1
        result = connection.execute(select(method).where(method == "POST").limit(1))
        assert result.mappings().one()[method] == "POST"


@pytest.mark.parametrize(
    "method",
    [
        "get_columns",
        "get_pk_constraint",
        "get_foreign_keys",
        "get_indexes",
        "get_unique_constraints",
        "get_check_constraints",
    ],
)
def test_missing_dataset(reflection_engine, method):
    engine, requests = reflection_engine
    reflect = getattr(inspect(engine), method)
    with pytest.raises(exc.NoSuchTableError):
        reflect("api_requests", schema="other")
    assert requests == []
    with pytest.raises(exc.NoSuchTableError):
        reflect("unknown")
    assert requests == [b"SHOW TABLES\nFORMAT JSON"]


def test_reflect_dataset_with_quoted_name(monkeypatch):
    name = 'events "50%%"'
    queries = []

    def post(client, url, *, content, **kwargs):
        queries.append(content)
        if content.startswith(b"SHOW TABLES"):
            response = recorded("show_tables").json()
            response["data"] = [{"dataset": name}]
            return httpx.Response(200, json=response)
        return recorded("select_zero_rows")

    monkeypatch.setattr(httpx.Client, "post", post)
    engine = create_engine("cfwae://account:token@")
    try:
        metadata = MetaData()
        metadata.reflect(engine)
        assert list(metadata.tables[name].c.keys()) == ["blob1"]
        assert queries == [
            b"SHOW TABLES\nFORMAT JSON",
            b'SELECT * FROM "events ""50%%""" LIMIT 0\nFORMAT JSON',
        ]
    finally:
        engine.dispose()
