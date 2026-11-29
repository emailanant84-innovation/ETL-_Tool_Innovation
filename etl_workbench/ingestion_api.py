from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from etl_workbench import ingestion
from etl_workbench import models as m
from etl_workbench.database import Db, require
from etl_workbench.git_source import sha256
from etl_workbench.mapping_spec import Name
from etl_workbench.pipeline_api import Preview, csv_preview, read_csv
from etl_workbench.schemas import Input, Record, Timestamp

router = APIRouter(prefix="/api", tags=["Incremental CSV ingestion"])


class SourceCreate(Input):
    name: Name
    initial_checkpoint: int = Field(default=0, ge=0, lt=ingestion.MAX_SEQUENCE)


class SourceView(Record):
    name: str
    checkpoint: int
    created_at: Timestamp


class SchemaView(Record):
    version: int
    schema_sha256: str
    columns: list[str]
    created_at: Timestamp


class HeaderDrift(BaseModel):
    added: list[str]
    removed: list[str]
    reordered: bool


class ReceiptView(Record):
    sequence: int
    filename: str
    sha256: str
    columns: list[str]
    row_count: int
    state: m.IngestionState
    drift: HeaderDrift | None
    review_note: str
    reviewed_at: Timestamp | None
    schema_id: UUID | None
    raw_batch_id: UUID | None
    created_at: Timestamp


class SourceDetail(BaseModel):
    source: SourceView
    schemas: list[SchemaView]
    receipts: list[ReceiptView]


class ReceiptReview(Input):
    approve: bool
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]


@router.get("/features/{feature_id}/ingestion/sources", response_model=list[SourceView])
def list_sources(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    return db.scalars(
        select(m.IngestionSource)
        .where(m.IngestionSource.feature_id == feature_id)
        .order_by(m.IngestionSource.name, m.IngestionSource.id)
    ).all()


@router.post(
    "/features/{feature_id}/ingestion/sources",
    status_code=201,
    response_model=SourceView,
)
def create_source(feature_id: UUID, payload: SourceCreate, db: Db):
    require(db, m.Feature, feature_id)
    source = m.IngestionSource(
        feature_id=feature_id,
        name=payload.name,
        checkpoint=payload.initial_checkpoint,
    )
    db.add(source)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A source with this name already exists in the feature.") from exc
    return source


@router.get("/ingestion/sources/{source_id}", response_model=SourceDetail)
def source_details(source_id: UUID, db: Db):
    source = require(db, m.IngestionSource, source_id)
    schemas = db.scalars(
        select(m.SourceSchemaVersion)
        .where(m.SourceSchemaVersion.source_id == source_id)
        .order_by(m.SourceSchemaVersion.version.desc())
    ).all()
    receipts = db.scalars(
        select(m.IngestionReceipt)
        .where(m.IngestionReceipt.source_id == source_id)
        .order_by(m.IngestionReceipt.sequence.desc(), m.IngestionReceipt.created_at.desc())
    ).all()
    return SourceDetail(
        source=SourceView.model_validate(source),
        schemas=[SchemaView.model_validate(schema) for schema in schemas],
        receipts=[ReceiptView.model_validate(receipt) for receipt in receipts],
    )


@router.post(
    "/ingestion/sources/{source_id}/batches",
    status_code=201,
    response_model=ReceiptView,
    responses={
        202: {"description": "Header change held for review"},
        200: {"description": "Replay"},
    },
)
def submit_batch(
    source_id: UUID,
    sequence: Annotated[int, Query(ge=1, le=ingestion.MAX_SEQUENCE)],
    filename: Annotated[str, Query(min_length=1, max_length=200)],
    content: Annotated[bytes, Depends(read_csv)],
    response: Response,
    db: Db,
):
    source = ingestion.lock_source(db, source_id)
    if source is None:
        raise HTTPException(404, "Ingestion source not found.")
    try:
        receipt, created = ingestion.submit(db, source, sequence, filename, content)
    except ingestion.IngestionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not created:
        response.status_code = 200
    elif receipt.state == m.IngestionState.HELD:
        response.status_code = 202
    return receipt


@router.post("/ingestion/receipts/{receipt_id}/review", response_model=ReceiptView)
def review_receipt(receipt_id: UUID, payload: ReceiptReview, db: Db):
    initial = require(db, m.IngestionReceipt, receipt_id)
    source = ingestion.lock_source(db, initial.source_id)
    if source is None:
        raise HTTPException(404, "Ingestion source not found.")
    db.refresh(initial)
    try:
        return ingestion.review(db, source, initial, approve=payload.approve, note=payload.note)
    except ingestion.IngestionConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/ingestion/receipts/{receipt_id}/preview", response_model=Preview)
def preview_receipt(receipt_id: UUID, db: Db):
    receipt = require(db, m.IngestionReceipt, receipt_id)
    content = (
        require(db, m.RawBatch, receipt.raw_batch_id).content
        if receipt.raw_batch_id
        else receipt.staged_csv
    )
    if content is None or receipt.sha256 != sha256(content):
        raise HTTPException(409, "The CSV does not match its recorded fingerprint.")
    return csv_preview(content)
