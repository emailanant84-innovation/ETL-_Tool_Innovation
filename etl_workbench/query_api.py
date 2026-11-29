from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field, PositiveInt, StringConstraints
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from etl_workbench import models as m
from etl_workbench import snapshot_sql
from etl_workbench.auth import AUTHOR, Actor
from etl_workbench.database import Db, require
from etl_workbench.git_source import sha256
from etl_workbench.mapping_engine import parse_csv
from etl_workbench.release_contract import fingerprint_rows
from etl_workbench.schemas import Input, Record, Timestamp

router = APIRouter(prefix="/api", tags=["Snapshot queries"])
PAGE_SIZE = 50
DUPLICATE_NAME = "A saved query already uses this name in the feature."
Kind = Literal["landed", "curated"]
Sql = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=snapshot_sql.MAX_SQL_BYTES),
    AfterValidator(snapshot_sql.validate_sql),
]


class Landed(Input):
    kind: Literal["landed"] = "landed"
    id: UUID


class Curated(Input):
    kind: Literal["curated"] = "curated"
    id: PositiveInt


SnapshotRef = Annotated[Landed | Curated, Field(discriminator="kind")]


class SnapshotView(BaseModel):
    snapshot: SnapshotRef
    title: str
    row_count: int
    sha256: str
    created_at: Timestamp
    deployment_id: int | None = None


class SnapshotPage(BaseModel):
    items: list[SnapshotView]
    next_offset: int | None


class SnapshotSchema(SnapshotView):
    columns: list[snapshot_sql.Column]


class QueryInput(Input):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    sql: Sql


class QueryUpdate(QueryInput):
    revision: PositiveInt


class QueryView(Record):
    name: str
    sql: str
    revision: int
    updated_by: str
    updated_at: Timestamp


class QueryHistory(Record):
    snapshot: SnapshotRef
    snapshot_sha256: str
    sql: str
    executed_by: str
    created_at: Timestamp
    returned_rows: int
    truncated: bool


class QueryWorkspace(BaseModel):
    saved: list[QueryView]
    history: list[QueryHistory]


class QueryRequest(Input):
    snapshot: SnapshotRef
    sql: Sql


class QueryResult(BaseModel):
    audit: QueryHistory
    columns: list[str]
    rows: list[list[snapshot_sql.Cell]]


def snapshot_view(row: m.RawBatch | m.PipelineRun) -> SnapshotView:
    if isinstance(row, m.RawBatch):
        return SnapshotView(
            snapshot=Landed(id=row.id),
            title=row.filename,
            row_count=row.row_count,
            sha256=row.sha256,
            created_at=row.created_at,
        )
    return SnapshotView(
        snapshot=Curated(id=row.id),
        title=f"Run #{row.id} · {row.release.version}",
        row_count=row.output_rows,
        sha256=row.output_sha256,
        created_at=row.finished_at,
        deployment_id=row.deployment_id,
    )


@router.get("/features/{feature_id}/query-snapshots", response_model=SnapshotPage)
def list_snapshots(
    feature_id: UUID, db: Db, kind: Kind = "landed", offset: Annotated[int, Query(ge=0)] = 0
):
    require(db, m.Feature, feature_id)
    if kind == "landed":
        statement = (
            select(m.RawBatch)
            .where(m.RawBatch.feature_id == feature_id)
            .order_by(m.RawBatch.created_at.desc(), m.RawBatch.id)
        )
    else:
        statement = (
            select(m.PipelineRun)
            .join(m.PipelineRun.batch)
            .where(
                m.RawBatch.feature_id == feature_id,
                m.PipelineRun.status == m.PipelineStatus.SUCCEEDED,
            )
            .options(joinedload(m.PipelineRun.release))
            .order_by(m.PipelineRun.id.desc())
        )
    rows = db.scalars(statement.offset(offset).limit(PAGE_SIZE + 1)).all()
    return SnapshotPage(
        items=[snapshot_view(row) for row in rows[:PAGE_SIZE]],
        next_offset=offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
    )


def snapshot_record(db: Db, feature_id: UUID, ref: SnapshotRef) -> m.RawBatch | m.PipelineRun:
    if isinstance(ref, Landed):
        batch = db.get(m.RawBatch, ref.id)
        if batch is None or batch.feature_id != feature_id:
            raise HTTPException(404, "Snapshot not found for this feature.")
        return batch
    run = db.get(m.PipelineRun, ref.id)
    if run is None or run.batch.feature_id != feature_id:
        raise HTTPException(404, "Snapshot not found for this feature.")
    if run.status != m.PipelineStatus.SUCCEEDED or run.output is None:
        raise HTTPException(422, "Choose a successful curated snapshot.")
    return run


def snapshot_data(db: Db, feature_id: UUID, ref: SnapshotRef):
    record = snapshot_record(db, feature_id, ref)
    info = snapshot_view(record)
    if isinstance(record, m.RawBatch):
        if sha256(record.content) != info.sha256:
            raise HTTPException(409, "The landed snapshot fingerprint has changed.")
        names, rows = parse_csv(record.content)
    else:
        output = record.output
        fingerprint = fingerprint_rows(output)
        if (fingerprint.sha256, fingerprint.count) != (info.sha256, info.row_count):
            raise HTTPException(409, "The curated snapshot fingerprint has changed.")
        names = list(dict.fromkeys(key for row in output for key in row))
        rows = ([row.get(name) for name in names] for row in output)
    columns = snapshot_sql.query_columns(names, info.row_count)
    return info, columns, rows


def read_schema(db: Db, feature_id: UUID, snapshot: SnapshotRef) -> SnapshotSchema:
    try:
        info, columns, _ = snapshot_data(db, feature_id, snapshot)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return SnapshotSchema(**info.model_dump(), columns=columns)


@router.get(
    "/features/{feature_id}/query-snapshots/landed/{snapshot_id}", response_model=SnapshotSchema
)
def landed_schema(feature_id: UUID, snapshot_id: UUID, db: Db):
    return read_schema(db, feature_id, Landed(id=snapshot_id))


@router.get(
    "/features/{feature_id}/query-snapshots/curated/{snapshot_id}", response_model=SnapshotSchema
)
def curated_schema(feature_id: UUID, snapshot_id: PositiveInt, db: Db):
    return read_schema(db, feature_id, Curated(id=snapshot_id))


def query_view(query: m.SavedSnapshotQuery) -> QueryView:
    return QueryView(
        id=query.id,
        name=query.name,
        sql=query.sql,
        revision=query.revision,
        updated_by=query.editor.username,
        updated_at=query.updated_at,
    )


def history_view(record: m.SnapshotQueryRun) -> QueryHistory:
    return QueryHistory(
        id=record.id,
        snapshot=Landed(id=record.batch_id)
        if record.batch_id
        else Curated(id=record.pipeline_run_id),
        snapshot_sha256=record.snapshot_sha256,
        sql=record.sql,
        executed_by=record.executor.username,
        created_at=record.created_at,
        returned_rows=record.returned_rows,
        truncated=record.truncated,
    )


@router.get("/features/{feature_id}/queries", response_model=QueryWorkspace)
def workspace(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    saved = db.scalars(
        select(m.SavedSnapshotQuery)
        .where(m.SavedSnapshotQuery.feature_id == feature_id)
        .options(joinedload(m.SavedSnapshotQuery.editor))
        .order_by(m.SavedSnapshotQuery.name, m.SavedSnapshotQuery.id)
    )
    history = db.scalars(
        select(m.SnapshotQueryRun)
        .where(m.SnapshotQueryRun.feature_id == feature_id)
        .options(joinedload(m.SnapshotQueryRun.executor))
        .order_by(m.SnapshotQueryRun.created_at.desc(), m.SnapshotQueryRun.id.desc())
        .limit(50)
    )
    return QueryWorkspace(
        saved=[query_view(query) for query in saved], history=[history_view(run) for run in history]
    )


@router.post(
    "/features/{feature_id}/queries",
    status_code=201,
    response_model=QueryView,
    dependencies=[AUTHOR],
)
def create_query(feature_id: UUID, payload: QueryInput, actor: Actor, db: Db):
    require(db, m.Feature, feature_id)
    query = m.SavedSnapshotQuery(
        feature_id=feature_id,
        **payload.model_dump(),
        updated_by=actor.id,
        updated_at=datetime.now(UTC),
    )
    db.add(query)
    try:
        db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, DUPLICATE_NAME) from exc
    return query_view(query)


@router.put(
    "/features/{feature_id}/queries/{query_id}", response_model=QueryView, dependencies=[AUTHOR]
)
def update_query(feature_id: UUID, query_id: UUID, payload: QueryUpdate, actor: Actor, db: Db):
    query = db.get(m.SavedSnapshotQuery, query_id)
    if query is None or query.feature_id != feature_id:
        raise HTTPException(404, "Saved query not found for this feature.")
    try:
        result = db.execute(
            update(m.SavedSnapshotQuery)
            .where(
                m.SavedSnapshotQuery.id == query_id,
                m.SavedSnapshotQuery.revision == payload.revision,
            )
            .values(
                name=payload.name,
                sql=payload.sql,
                revision=payload.revision + 1,
                updated_by=actor.id,
                updated_at=datetime.now(UTC),
            )
        )
        if not result.rowcount:
            raise HTTPException(409, "This query changed. Reload it before saving.")
        db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, DUPLICATE_NAME) from exc
    return query_view(query)


@router.post("/features/{feature_id}/query-runs", status_code=201, response_model=QueryResult)
def run_query(feature_id: UUID, payload: QueryRequest, actor: Actor, db: Db):
    executor = actor.id
    try:
        info, columns, rows = snapshot_data(db, feature_id, payload.snapshot)
        db.commit()
        result = snapshot_sql.execute(payload.sql, columns, rows)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    ref = payload.snapshot
    record = m.SnapshotQueryRun(
        feature_id=feature_id,
        batch_id=ref.id if isinstance(ref, Landed) else None,
        pipeline_run_id=ref.id if isinstance(ref, Curated) else None,
        snapshot_sha256=info.sha256,
        sql=payload.sql,
        executed_by=executor,
        returned_rows=len(result.rows),
        truncated=result.truncated,
        created_at=datetime.now(UTC),
    )
    db.add(record)
    db.commit()
    return QueryResult(audit=history_view(record), columns=result.columns, rows=result.rows)
