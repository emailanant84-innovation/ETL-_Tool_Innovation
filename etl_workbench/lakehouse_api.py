from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from etl_workbench import models as m
from etl_workbench.database import Db, require
from etl_workbench.iceberg_store import IcebergStore, LakehouseError, configured_root
from etl_workbench.lakehouse import pending_curated, pending_raw
from etl_workbench.pipeline_api import PREVIEW_COLUMNS, PREVIEW_ROWS, Preview
from etl_workbench.schemas import Record, Timestamp

router = APIRouter(prefix="/api", tags=["Lakehouse datasets"])


class DatasetView(Record):
    kind: str
    table_name: str
    snapshot_id: str
    data_sha256: str
    row_count: int
    columns: list[str]
    created_at: Timestamp
    raw_batch_id: UUID
    filename: str
    input_dataset_id: UUID | None
    pipeline_run_id: int | None
    deployment_id: int | None
    release_id: UUID | None
    release_version: str | None
    git_commit: str | None
    manifest_sha256: str | None
    mapping_version: str | None


class LakehouseView(BaseModel):
    configured: bool
    pending_raw: int
    pending_curated: int
    latest_published_run_id: int | None
    datasets: list[DatasetView]


@router.get("/features/{feature_id}/lakehouse", response_model=LakehouseView)
def feature_lakehouse(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    query = (
        select(m.LakehouseDataset, m.RawBatch.filename, m.PipelineRun)
        .join(m.RawBatch, m.RawBatch.id == m.LakehouseDataset.raw_batch_id)
        .outerjoin(m.PipelineRun, m.PipelineRun.id == m.LakehouseDataset.pipeline_run_id)
        .options(joinedload(m.PipelineRun.release))
        .where(m.LakehouseDataset.feature_id == feature_id)
        .order_by(m.LakehouseDataset.created_at.desc(), m.LakehouseDataset.id)
    )
    datasets = []
    for dataset, filename, run in db.execute(query):
        release = run.release if run else None
        mapping = release.manifest.get("mapping") if release else None
        datasets.append(
            DatasetView(
                id=dataset.id,
                kind="curated" if run else "raw",
                table_name=dataset.table_name,
                snapshot_id=str(dataset.snapshot_id),
                data_sha256=dataset.data_sha256,
                row_count=dataset.row_count,
                columns=dataset.columns,
                created_at=dataset.created_at,
                raw_batch_id=dataset.raw_batch_id,
                filename=filename,
                input_dataset_id=dataset.input_dataset_id,
                pipeline_run_id=dataset.pipeline_run_id,
                deployment_id=run.deployment_id if run else None,
                release_id=release.id if release else None,
                release_version=release.version if release else None,
                git_commit=release.manifest["commit_sha"] if release else None,
                manifest_sha256=release.manifest_sha256 if release else None,
                mapping_version=f"{mapping['name']} · {mapping['version']}" if mapping else None,
            )
        )
    latest = db.scalar(
        select(m.PipelineRun.id)
        .join(m.PipelineRun.batch)
        .where(
            m.RawBatch.feature_id == feature_id,
            m.PipelineRun.status == m.PipelineStatus.SUCCEEDED,
            m.PipelineRun.deployment_id.is_(None),
        )
        .order_by(m.PipelineRun.id.desc())
        .limit(1)
    )
    return LakehouseView(
        configured=configured_root() is not None,
        pending_raw=db.scalar(select(func.count()).select_from(pending_raw(feature_id).subquery())),
        pending_curated=db.scalar(
            select(func.count()).select_from(pending_curated(feature_id).subquery())
        ),
        latest_published_run_id=latest,
        datasets=datasets,
    )


@router.get("/lakehouse/datasets/{dataset_id}/preview", response_model=Preview)
def dataset_preview(dataset_id: UUID, db: Db):
    dataset = require(db, m.LakehouseDataset, dataset_id)
    root = configured_root()
    if root is None:
        raise HTTPException(503, "Configure the Iceberg warehouse to preview this dataset.")
    store = IcebergStore(root)
    if store.identity != dataset.warehouse_id:
        raise HTTPException(409, "This dataset belongs to a different Iceberg warehouse.")
    try:
        rows = store.preview(
            dataset.table_name,
            dataset.snapshot_id,
            dataset.artifact_key,
            dataset.data_sha256,
            PREVIEW_ROWS,
        )
    except LakehouseError as exc:
        raise HTTPException(503, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "The recorded Iceberg data could not be read.") from exc
    columns = dataset.columns[:PREVIEW_COLUMNS]
    return Preview(
        columns=columns,
        rows=[[row.get(column) for column in columns] for row in rows],
        total_rows=dataset.row_count,
        total_columns=len(dataset.columns),
    )
