from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from etl_workbench import models as m
from etl_workbench.auth import AUTHOR
from etl_workbench.database import Db, require
from etl_workbench.git_source import sha256
from etl_workbench.mapping_engine import MAX_CSV_BYTES, evaluator_sha256, prepare_input
from etl_workbench.mapping_spec import (
    MappingCreate,
    MappingSnapshot,
    ReferenceCreate,
    ReferenceSnapshot,
)
from etl_workbench.pipeline_api import Preview, csv_preview
from etl_workbench.release_contract import canonical_json

router = APIRouter(prefix="/api", tags=["Mappings and reference data"])


class MappingLibrary(BaseModel):
    mappings: list[MappingSnapshot]
    references: list[ReferenceSnapshot]


def reference_snapshot(row: m.ReferenceVersion) -> ReferenceSnapshot:
    return ReferenceSnapshot(id=row.id, name=row.name, version=row.version, entries=row.entries)


def mapping_snapshot(row: m.MappingVersion) -> MappingSnapshot:
    return MappingSnapshot(id=row.id, name=row.name, version=row.version, **row.definition)


def feature_mapping(db: Db, feature_id: UUID, mapping_id: UUID) -> MappingSnapshot:
    row = require(db, m.MappingVersion, mapping_id)
    if row.feature_id != feature_id:
        raise HTTPException(404, "Mapping version not found in this feature.")
    return mapping_snapshot(row)


@router.get("/features/{feature_id}/mappings", response_model=MappingLibrary)
def library(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    references = db.scalars(
        select(m.ReferenceVersion)
        .where(m.ReferenceVersion.feature_id == feature_id)
        .order_by(
            m.ReferenceVersion.name, m.ReferenceVersion.created_at.desc(), m.ReferenceVersion.id
        )
    )
    mappings = db.scalars(
        select(m.MappingVersion)
        .where(m.MappingVersion.feature_id == feature_id)
        .order_by(m.MappingVersion.name, m.MappingVersion.created_at.desc(), m.MappingVersion.id)
    )
    return MappingLibrary(
        references=[reference_snapshot(row) for row in references],
        mappings=[mapping_snapshot(row) for row in mappings],
    )


@router.post(
    "/features/{feature_id}/references",
    status_code=201,
    response_model=ReferenceSnapshot,
    dependencies=[AUTHOR],
)
def create_reference(feature_id: UUID, payload: ReferenceCreate, db: Db):
    require(db, m.Feature, feature_id)
    row = m.ReferenceVersion(feature_id=feature_id, **payload.model_dump(mode="json"))
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This lookup version already exists in this feature.") from exc
    return reference_snapshot(row)


@router.post(
    "/features/{feature_id}/mappings",
    status_code=201,
    response_model=MappingSnapshot,
    dependencies=[AUTHOR],
)
def create_mapping(feature_id: UUID, payload: MappingCreate, db: Db):
    require(db, m.Feature, feature_id)
    reference_ids = {field.reference_id for field in payload.fields if field.reference_id}
    references = (
        db.scalars(
            select(m.ReferenceVersion)
            .where(
                m.ReferenceVersion.feature_id == feature_id,
                m.ReferenceVersion.id.in_(reference_ids),
            )
            .order_by(m.ReferenceVersion.id)
        ).all()
        if reference_ids
        else []
    )
    if len(references) != len(reference_ids):
        raise HTTPException(422, "Select lookup versions that belong to this feature.")

    definition = {
        "fields": [field.model_dump(mode="json") for field in payload.fields],
        "references": [reference_snapshot(ref).model_dump(mode="json") for ref in references],
        "evaluator_sha256": evaluator_sha256(),
    }
    if len(canonical_json(definition)) > MAX_CSV_BYTES:
        raise HTTPException(422, "The mapping and its lookup values must fit within 1 MiB.")
    row = m.MappingVersion(
        feature_id=feature_id,
        name=payload.name,
        version=payload.version,
        definition=definition,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This mapping version already exists in this feature.") from exc
    return mapping_snapshot(row)


@router.get("/mappings/{mapping_id}/preview", response_model=Preview)
def preview_mapping(mapping_id: UUID, batch_id: UUID, db: Db):
    batch = require(db, m.RawBatch, batch_id)
    mapping = feature_mapping(db, batch.feature_id, mapping_id)
    if sha256(batch.content) != batch.sha256:
        raise HTTPException(409, "The raw batch fingerprint has changed.")
    try:
        return csv_preview(prepare_input(batch.content, mapping))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
