from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from etl_workbench.main import create_app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = f"sqlite:///{tmp_path / 'workbench.sqlite3'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def postgres_feed(monkeypatch):
    """An isolated feed whose view is visible during a read-only transaction."""
    import os
    from uuid import uuid4

    import psycopg
    from psycopg import sql
    from psycopg.types.json import Jsonb

    dsn = os.environ.get("ETL_TEST_PG_SOURCE_DSN")
    if not dsn:
        pytest.skip("Set ETL_TEST_PG_SOURCE_DSN to a disposable PostgreSQL database.")
    monkeypatch.setenv("ETL_SOURCE_CUSTOMERS_DSN", dsn)
    schema = "source_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        base = sql.Identifier(schema, "deliveries")
        view = sql.Identifier(schema, "customer_changes")
        try:
            connection.execute(
                sql.SQL(
                    "CREATE TABLE {} (sequence integer PRIMARY KEY, payload jsonb NOT NULL)"
                ).format(base)
            )
            connection.execute(
                sql.SQL(
                    "CREATE VIEW {} AS SELECT * FROM {} "
                    "WHERE current_setting('transaction_read_only') = 'on'"
                ).format(view, base)
            )

            def send(sequence, payload):
                connection.execute(
                    sql.SQL("INSERT INTO {} (sequence, payload) VALUES (%s, %s)").format(base),
                    (sequence, Jsonb(payload)),
                )

            yield schema, send
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
