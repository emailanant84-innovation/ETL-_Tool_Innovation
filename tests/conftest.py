from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from etl_workbench.main import create_app
from etl_workbench.operators import provision


class WorkbenchClient(TestClient):
    approver_headers: dict[str, str]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = f"sqlite:///{tmp_path / 'workbench.sqlite3'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    with WorkbenchClient(create_app()) as test_client:
        with Session(test_client.app.state.engine) as db:
            author = provision(db, "test-author", ["author", "validator", "operator", "approver"])
            approver = provision(db, "test-approver", ["approver"])
        test_client.headers["Authorization"] = f"Bearer {author}"
        test_client.approver_headers = {"Authorization": f"Bearer {approver}"}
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
