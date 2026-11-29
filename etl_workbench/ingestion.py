"""Ordered file admission backed by source checkpoints and versioned CSV headers."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench.git_source import sha256
from etl_workbench.pipeline import prepare_raw_batch, stage_raw_batch
from etl_workbench.release_contract import canonical_json

MAX_SEQUENCE = 2_147_483_647


class IngestionConflict(ValueError):
    pass


def lock_source(db: Session, source_id: UUID) -> m.IngestionSource | None:
    # Lock the source before checking its checkpoint or modifying its receipts.
    db.execute(
        update(m.IngestionSource)
        .where(m.IngestionSource.id == source_id)
        .values(checkpoint=m.IngestionSource.checkpoint)
    )
    return db.get(m.IngestionSource, source_id, populate_existing=True)


def active_schema(db: Session, source_id: UUID) -> m.SourceSchemaVersion | None:
    return db.scalar(
        select(m.SourceSchemaVersion)
        .where(m.SourceSchemaVersion.source_id == source_id)
        .order_by(m.SourceSchemaVersion.version.desc())
        .limit(1)
    )


def compare_headers(previous: list[str], observed: list[str]) -> dict:
    before, after = set(previous), set(observed)
    return {
        "added": [column for column in observed if column not in before],
        "removed": [column for column in previous if column not in after],
        "reordered": (
            [column for column in previous if column in after]
            != [column for column in observed if column in before]
        ),
    }


def accept(
    db: Session,
    source: m.IngestionSource,
    receipt: m.IngestionReceipt,
    batch: m.RawBatch,
    schema: m.SourceSchemaVersion | None,
) -> None:
    if schema is None or schema.columns != batch.columns:
        schema = m.SourceSchemaVersion(
            source_id=source.id,
            version=schema.version + 1 if schema else 1,
            columns=batch.columns,
            schema_sha256=sha256(canonical_json(batch.columns)),
        )
        db.add(schema)
        db.flush()
    landed, _ = stage_raw_batch(db, batch)
    receipt.raw_batch_id = landed.id
    receipt.schema_id = schema.id
    receipt.state = m.IngestionState.ACCEPTED
    receipt.staged_csv = None
    source.checkpoint = receipt.sequence


def stage_submission(
    db: Session,
    source: m.IngestionSource,
    sequence: int,
    filename: str,
    content: bytes,
) -> tuple[m.IngestionReceipt, bool]:
    digest = sha256(content)
    by_sequence = select(m.IngestionReceipt).where(
        m.IngestionReceipt.source_id == source.id,
        m.IngestionReceipt.sequence == sequence,
    )
    if existing := db.scalar(by_sequence.where(m.IngestionReceipt.sha256 == digest)):
        return existing, False
    if sequence != source.checkpoint + 1:
        raise IngestionConflict(f"The next sequence is {source.checkpoint + 1}.")
    if db.scalar(by_sequence.where(m.IngestionReceipt.state == m.IngestionState.HELD)):
        raise IngestionConflict("Review the held submission before replacing this sequence.")

    batch = prepare_raw_batch(source.feature_id, filename, content)
    schema = active_schema(db, source.id)
    receipt = m.IngestionReceipt(
        source_id=source.id,
        sequence=sequence,
        filename=filename,
        sha256=digest,
        columns=batch.columns,
        row_count=batch.row_count,
        state=m.IngestionState.HELD,
        created_at=datetime.now(UTC),
    )
    db.add(receipt)
    if schema is not None and schema.columns != batch.columns:
        receipt.drift = compare_headers(schema.columns, batch.columns)
        receipt.staged_csv = content
    else:
        accept(db, source, receipt, batch, schema)
    return receipt, True


def submit(
    db: Session,
    source: m.IngestionSource,
    sequence: int,
    filename: str,
    content: bytes,
) -> tuple[m.IngestionReceipt, bool]:
    result = stage_submission(db, source, sequence, filename, content)
    db.commit()
    return result


def review(
    db: Session,
    source: m.IngestionSource,
    receipt: m.IngestionReceipt,
    *,
    approve: bool,
    note: str,
) -> m.IngestionReceipt:
    target = m.IngestionState.ACCEPTED if approve else m.IngestionState.REJECTED
    if receipt.state == target and receipt.reviewed_at is not None:
        return receipt
    if receipt.state != m.IngestionState.HELD or receipt.sequence != source.checkpoint + 1:
        raise IngestionConflict("This submission is no longer awaiting review at the checkpoint.")

    if approve:
        content = receipt.staged_csv
        if content is None or sha256(content) != receipt.sha256:
            raise IngestionConflict("The staged CSV does not match its recorded fingerprint.")
        batch = prepare_raw_batch(source.feature_id, receipt.filename, content)
        accept(db, source, receipt, batch, active_schema(db, source.id))
    else:
        receipt.state = m.IngestionState.REJECTED

    receipt.review_note = note
    receipt.reviewed_at = datetime.now(UTC)
    db.commit()
    return receipt
