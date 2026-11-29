"""Archive a feature's immutable raw batches and successful runs in Apache Iceberg."""

import argparse
import time
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench.database import build_engine, database_url
from etl_workbench.git_source import sha256
from etl_workbench.iceberg_store import IcebergStore, LakehouseError, configured_root, table_name
from etl_workbench.mapping_engine import parse_csv
from etl_workbench.release_contract import fingerprint_rows


def pending_raw(feature_id: UUID):
    receipt = (
        select(m.LakehouseDataset.id)
        .where(
            m.LakehouseDataset.raw_batch_id == m.RawBatch.id,
            m.LakehouseDataset.pipeline_run_id.is_(None),
        )
        .exists()
    )
    return select(m.RawBatch.id).where(m.RawBatch.feature_id == feature_id, ~receipt)


def pending_curated(feature_id: UUID):
    receipt = (
        select(m.LakehouseDataset.id)
        .where(
            m.LakehouseDataset.pipeline_run_id == m.PipelineRun.id,
        )
        .exists()
    )
    return (
        select(m.PipelineRun.id)
        .join(m.PipelineRun.batch)
        .where(
            m.RawBatch.feature_id == feature_id,
            m.PipelineRun.status == m.PipelineStatus.SUCCEEDED,
            ~receipt,
        )
    )


def sync_feature(db: Session, store: IcebergStore, feature_id: UUID) -> tuple[int, int]:
    if db.get(m.Feature, feature_id) is None:
        raise LakehouseError("Feature not found.")
    db.commit()
    raw_count = curated_count = 0

    with store.writer() as catalog:
        if db.scalar(
            select(m.LakehouseDataset.id)
            .where(
                m.LakehouseDataset.warehouse_id != store.identity,
            )
            .limit(1)
        ):
            raise LakehouseError(
                "Use the warehouse directory already recorded by this application database."
            )

        raw_ids = db.scalars(
            pending_raw(feature_id).order_by(m.RawBatch.created_at, m.RawBatch.id)
        ).all()
        db.commit()
        for batch_id in raw_ids:
            batch = db.get(m.RawBatch, batch_id)
            content, digest = batch.content, batch.sha256
            if sha256(content) != digest:
                raise LakehouseError("The landed CSV differs from its original fingerprint.")
            columns, rows = parse_csv(content)
            if columns != batch.columns or len(rows) != batch.row_count:
                raise LakehouseError("The landed CSV differs from its recorded metadata.")
            payload = [dict(zip(columns, row, strict=True)) for row in rows]
            name = table_name(feature_id, raw=True)
            key = f"raw:{batch_id}"
            db.commit()
            snapshot = store.append(catalog, name, key, digest, payload, source_csv=content)
            db.add(
                m.LakehouseDataset(
                    feature_id=feature_id,
                    artifact_key=key,
                    raw_batch_id=batch_id,
                    warehouse_id=store.identity,
                    table_name=name,
                    snapshot_id=snapshot,
                    data_sha256=digest,
                    row_count=len(payload),
                    columns=columns,
                )
            )
            db.commit()
            raw_count += 1

        run_ids = db.scalars(pending_curated(feature_id).order_by(m.PipelineRun.id)).all()
        db.commit()
        for run_id in run_ids:
            run = db.get(m.PipelineRun, run_id)
            if run.output is None:
                raise LakehouseError("The successful run is missing its curated output.")
            source = db.scalar(
                select(m.LakehouseDataset).where(
                    m.LakehouseDataset.artifact_key == f"raw:{run.batch_id}",
                )
            )
            if source is None:
                # A new batch and run may have landed after this sync selected its raw batches.
                continue

            rows = run.output
            result = fingerprint_rows(rows)
            if result.sha256 != run.output_sha256 or result.count != run.output_rows:
                raise LakehouseError("The curated rows differ from their recorded fingerprint.")
            columns = list(dict.fromkeys(key for row in rows for key in row))
            input_id, input_snapshot, batch_id = source.id, source.snapshot_id, run.batch_id
            name = table_name(feature_id, raw=False)
            key = f"curated:{run_id}"
            db.commit()
            snapshot = store.append(
                catalog,
                name,
                key,
                result.sha256,
                rows,
                input_snapshot=input_snapshot,
            )
            db.add(
                m.LakehouseDataset(
                    feature_id=feature_id,
                    artifact_key=key,
                    raw_batch_id=batch_id,
                    warehouse_id=store.identity,
                    table_name=name,
                    snapshot_id=snapshot,
                    data_sha256=result.sha256,
                    row_count=result.count,
                    columns=columns,
                    pipeline_run_id=run_id,
                    input_dataset_id=input_id,
                )
            )
            db.commit()
            curated_count += 1

    return raw_count, curated_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feature_id", type=UUID)
    parser.add_argument("--watch", action="store_true", help="Sync every five seconds.")
    args = parser.parse_args()
    root = configured_root()
    if root is None:
        parser.exit(2, "Set ETL_LAKEHOUSE_DIR to a local warehouse directory.\n")
    engine = build_engine(database_url())
    try:
        while True:
            with Session(engine) as db:
                raw, curated = sync_feature(db, IcebergStore(root), args.feature_id)
            if raw or curated or not args.watch:
                print(f"Recorded {raw} raw and {curated} curated Iceberg snapshots.", flush=True)
            if not args.watch:
                return 0
            time.sleep(5)
    except (LakehouseError, OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        return 130
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
