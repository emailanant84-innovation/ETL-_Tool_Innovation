import os
from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlalchemy import create_engine, event, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from etl_workbench.models import Base, SchedulerLock


def database_url() -> str:
    return os.environ.get("DATABASE_URL", "sqlite:///./workbench.sqlite3")


def build_engine(url: str) -> Engine:
    options = {"poolclass": StaticPool} if url == "sqlite://" else {}
    engine = create_engine(url, **options)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys = ON")

    return engine


def get_session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


def lock_scheduler(db: Session) -> None:
    # Serialize queue claims, dependency edits, and deployment activation on either database.
    db.execute(update(SchedulerLock).where(SchedulerLock.id == 1).values(id=1))


Db = Annotated[Session, Depends(get_session)]


def require[T: Base](db: Session, model: type[T], item_id: UUID) -> T:
    item = db.get(model, item_id)
    if item is None:
        raise HTTPException(404, "Work item not found.")
    return item
