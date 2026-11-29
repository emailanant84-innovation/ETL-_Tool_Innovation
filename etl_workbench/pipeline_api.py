from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, JsonValue
from sqlalchemy import select
from sqlalchemy.orm import contains_eager, joinedload

from etl_workbench import models as m
from etl_workbench.auth import OPERATOR, Actor
from etl_workbench.database import Db, require
from etl_workbench.git_source import sha256
from etl_workbench.mapping_engine import MAX_CSV_BYTES, parse_csv
from etl_workbench.pipeline import (
    StopConflict,
    land_batch,
    passing_verification,
    request_stop,
    run_detail,
    run_status,
)
from etl_workbench.schemas import Record, Timestamp

router = APIRouter(prefix="/api", tags=["Development pipeline"])
PREVIEW_ROWS = 100
PREVIEW_COLUMNS = 50


class BatchView(Record):
    filename: str
    sha256: str
    columns: list[str]
    row_count: int
    created_at: Timestamp


class RunView(BaseModel):
    id: int
    batch_id: UUID
    release_id: UUID
    release_version: str
    verification_id: UUID
    deployment_id: int | None
    input_sha256: str
    manifest_sha256: str
    commit_sha: str
    image_id: str
    started_at: Timestamp
    finished_at: Timestamp | None
    status: str
    detail: str
    output_rows: int | None
    output_sha256: str | None
    mapping_version: str | None
    can_stop: bool
    stop_requested_by: str | None
    stop_requested_at: Timestamp | None


class EligibleRelease(Record):
    version: str


class PipelineView(BaseModel):
    batches: list[BatchView]
    runs: list[RunView]
    latest_published_run_id: int | None
    eligible_releases: list[EligibleRelease]


class Preview(BaseModel):
    columns: list[str]
    rows: list[list[JsonValue]]
    total_columns: int
    total_rows: int


async def read_csv(request: Request) -> bytes:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "text/csv":
        raise HTTPException(415, "Upload the file as text/csv.")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_CSV_BYTES:
            raise HTTPException(413, "Choose a CSV file of 1 MiB or less.")
        content.extend(chunk)
    return bytes(content)


@router.post(
    "/features/{feature_id}/pipeline/batches",
    status_code=201,
    response_model=BatchView,
    dependencies=[OPERATOR],
)
def upload_batch(
    feature_id: UUID,
    filename: Annotated[str, Query(min_length=1, max_length=200)],
    content: Annotated[bytes, Depends(read_csv)],
    response: Response,
    db: Db,
):
    require(db, m.Feature, feature_id)
    try:
        batch, created = land_batch(db, feature_id, filename, content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not created:
        response.status_code = 200
    return batch


def run_view(run: m.PipelineRun) -> RunView:
    mapping = run.release.manifest.get("mapping")
    status = run_status(run)
    control = run.control
    return RunView(
        id=run.id,
        batch_id=run.batch_id,
        release_id=run.release_id,
        release_version=run.release.version,
        verification_id=run.verification_id,
        deployment_id=run.deployment_id,
        input_sha256=run.batch.sha256,
        manifest_sha256=run.release.manifest_sha256,
        commit_sha=run.release.manifest["commit_sha"],
        image_id=run.release.manifest["image_id"],
        started_at=run.started_at,
        finished_at=run.finished_at,
        status=status,
        detail=run_detail(run, status),
        output_rows=run.output_rows,
        output_sha256=run.output_sha256,
        mapping_version=f"{mapping['name']} · {mapping['version']}" if mapping else None,
        can_stop=status == "running" and control is not None,
        stop_requested_by=control.requester.username if control and control.requester else None,
        stop_requested_at=control.requested_at if control else None,
    )


def list_batches(db: Db, feature_id: UUID) -> list[BatchView]:
    batches = db.scalars(
        select(m.RawBatch)
        .where(m.RawBatch.feature_id == feature_id)
        .order_by(m.RawBatch.created_at.desc(), m.RawBatch.id)
    ).all()
    return [BatchView.model_validate(batch) for batch in batches]


def run_summaries(feature_id: UUID):
    return (
        select(m.PipelineRun)
        .join(m.PipelineRun.batch)
        .where(m.RawBatch.feature_id == feature_id)
        .options(
            joinedload(m.PipelineRun.batch),
            joinedload(m.PipelineRun.release),
            joinedload(m.PipelineRun.control).joinedload(m.PipelineRunControl.requester),
        )
        .order_by(m.PipelineRun.id.desc())
    )


def feature_run(db: Db, feature_id: UUID, run_id: int) -> m.PipelineRun:
    run = db.scalar(
        select(m.PipelineRun)
        .join(m.PipelineRun.batch)
        .where(m.PipelineRun.id == run_id, m.RawBatch.feature_id == feature_id)
        .options(
            contains_eager(m.PipelineRun.batch),
            joinedload(m.PipelineRun.release),
            joinedload(m.PipelineRun.flow_trace),
            joinedload(m.PipelineRun.control),
        )
    )
    if run is None:
        raise HTTPException(404, "Pipeline run not found in this feature.")
    return run


@router.post(
    "/features/{feature_id}/pipeline/runs/{run_id}/stop",
    status_code=202,
    response_model=RunView,
    dependencies=[OPERATOR],
)
def stop_pipeline_run(feature_id: UUID, run_id: int, db: Db, actor: Actor):
    run = feature_run(db, feature_id, run_id)
    try:
        request_stop(db, run, actor.id)
    except StopConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return run_view(run)


@router.get("/features/{feature_id}/pipeline", response_model=PipelineView)
def feature_pipeline(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    runs = db.scalars(run_summaries(feature_id).where(m.PipelineRun.deployment_id.is_(None))).all()
    latest = next((run.id for run in runs if run.status == m.PipelineStatus.SUCCEEDED), None)
    eligible = db.scalars(
        select(m.Release)
        .where(
            m.Release.feature_id == feature_id,
            passing_verification().correlate(m.Release).exists(),
        )
        .order_by(m.Release.created_at.desc(), m.Release.id)
    ).all()
    return PipelineView(
        batches=list_batches(db, feature_id),
        runs=[run_view(run) for run in runs],
        latest_published_run_id=latest,
        eligible_releases=[EligibleRelease.model_validate(release) for release in eligible],
    )


@router.get("/pipeline/batches/{batch_id}/preview", response_model=Preview)
def raw_preview(batch_id: UUID, db: Db):
    batch = require(db, m.RawBatch, batch_id)
    if sha256(batch.content) != batch.sha256:
        raise HTTPException(409, "The raw batch fingerprint has changed.")
    return csv_preview(batch.content)


def csv_preview(content: bytes) -> Preview:
    columns, rows = parse_csv(content)
    return Preview(
        columns=columns[:PREVIEW_COLUMNS],
        rows=[row[:PREVIEW_COLUMNS] for row in rows[:PREVIEW_ROWS]],
        total_columns=len(columns),
        total_rows=len(rows),
    )


@router.get("/pipeline/runs/{run_id}/output", response_model=Preview)
def curated_preview(run_id: int, db: Db):
    run = db.get(m.PipelineRun, run_id)
    if run is None:
        raise HTTPException(404, "Pipeline run not found.")
    if run.status != m.PipelineStatus.SUCCEEDED or run.output is None:
        raise HTTPException(409, "Curated output is available for successful runs.")
    return rows_preview(run.output)


def rows_preview(rows: list[dict]) -> Preview:
    columns = list(dict.fromkeys(key for row in rows for key in row))
    preview_columns = columns[:PREVIEW_COLUMNS]
    return Preview(
        columns=preview_columns,
        rows=[[row.get(column) for column in preview_columns] for row in rows[:PREVIEW_ROWS]],
        total_columns=len(columns),
        total_rows=len(rows),
    )
