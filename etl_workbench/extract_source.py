"""Extract numbered PostgreSQL change deliveries into an incremental CSV source."""

import argparse
import csv
import json
import os
import time
from dataclasses import dataclass
from io import StringIO
from uuid import UUID

import psycopg
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from etl_workbench import ingestion
from etl_workbench import models as m
from etl_workbench.database import build_engine, database_url
from etl_workbench.git_source import sha256
from etl_workbench.managed_spec import ChangeDelivery, ManagedFeedSettings, Upsert
from etl_workbench.mapping_engine import MAX_CSV_BYTES, parse_csv
from etl_workbench.release_contract import canonical_json


class ExtractionError(ValueError):
    pass


@dataclass(frozen=True)
class Extraction:
    sequence: int
    state: str


def fetch_delivery(settings: ManagedFeedSettings, sequence: int) -> dict | None:
    env_name = f"ETL_SOURCE_{settings.connection_key}_DSN"
    dsn = os.environ.get(env_name)
    if not dsn:
        raise ExtractionError(f"Set {env_name} for this managed source.")
    try:
        with psycopg.connect(dsn, connect_timeout=5) as connection:
            connection.read_only = True
            connection.execute("SET LOCAL statement_timeout = '5s'")
            result = connection.execute(
                sql.SQL(
                    "SELECT CASE WHEN octet_length(payload::text) <= %s THEN payload::text END "
                    "FROM {} WHERE sequence = %s LIMIT 2"
                ).format(sql.Identifier(settings.schema_name, settings.table_name)),
                (MAX_CSV_BYTES, sequence),
            ).fetchall()
    except psycopg.Error as exc:
        raise ExtractionError(f"Could not read the PostgreSQL feed for {env_name}.") from exc
    if not result:
        return None
    if len(result) != 1:
        raise ExtractionError("The PostgreSQL feed contains more than one row for this sequence.")
    if result[0][0] is None:
        raise ExtractionError("The source payload is missing or exceeds 1 MiB.")
    try:
        payload = json.loads(result[0][0])
    except ValueError as exc:
        raise ExtractionError("The source payload is invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise ExtractionError("The source payload must be a JSON object.")
    return payload


def materialize(previous: bytes | None, delivery: ChangeDelivery, key_column: str) -> bytes:
    if key_column not in delivery.columns:
        raise ExtractionError("The delivery is missing its configured key column.")
    current: dict[str, dict[str, str]] = {}
    if previous is not None:
        columns, rows = parse_csv(previous)
        if key_column not in columns:
            raise ExtractionError("The previous snapshot is missing its configured key column.")
        for row in rows:
            values = dict(zip(columns, row, strict=True))
            key = values[key_column]
            if not key.strip() or key in current:
                raise ExtractionError("The previous snapshot has blank or duplicate keys.")
            current[key] = values

    for change in delivery.changes:
        if isinstance(change, Upsert):
            if change.values[key_column] != change.key:
                raise ExtractionError("An upsert row key differs from its change key.")
            current[change.key] = change.values
        else:
            current.pop(change.key, None)

    line = StringIO(newline="")
    writer = csv.writer(line)
    content = bytearray()

    def write(fields: list[str]) -> None:
        writer.writerow(fields)
        content.extend(line.getvalue().encode())
        line.seek(0)
        line.truncate()
        if len(content) > MAX_CSV_BYTES:
            raise ExtractionError("The materialized CSV exceeds the 1 MiB batch limit.")

    write(delivery.columns)
    for key in sorted(current):
        write([current[key].get(column, "") for column in delivery.columns])
    return bytes(content)


def prior_snapshot(db: Session, source: m.IngestionSource) -> bytes | None:
    if source.checkpoint == 0:
        return None
    batch = db.scalar(
        select(m.RawBatch)
        .join(m.IngestionReceipt, m.IngestionReceipt.raw_batch_id == m.RawBatch.id)
        .where(
            m.IngestionReceipt.source_id == source.id,
            m.IngestionReceipt.sequence == source.checkpoint,
            m.IngestionReceipt.state == m.IngestionState.ACCEPTED,
        )
    )
    if batch is None or sha256(batch.content) != batch.sha256:
        raise ExtractionError("The accepted source checkpoint has no matching CSV snapshot.")
    return batch.content


def extract_next(db: Session, source_id: UUID) -> Extraction:
    source = db.get(m.IngestionSource, source_id)
    if source is None or source.managed is None:
        raise ExtractionError("Choose a managed PostgreSQL source.")
    sequence = source.checkpoint + 1
    if sequence > ingestion.MAX_SEQUENCE:
        raise ExtractionError("The source has reached the supported sequence limit.")
    pending = select(m.IngestionReceipt.id).where(
        m.IngestionReceipt.source_id == source_id,
        m.IngestionReceipt.sequence == sequence,
        m.IngestionReceipt.state == m.IngestionState.HELD,
    )
    if db.scalar(pending):
        db.commit()
        return Extraction(sequence, "held")
    settings = ManagedFeedSettings.model_validate(source.managed)
    db.commit()
    source_payload = fetch_delivery(settings, sequence)
    if source_payload is None:
        return Extraction(sequence, "idle")
    try:
        delivery = ChangeDelivery.model_validate(source_payload)
    except ValidationError as exc:
        raise ExtractionError(
            "The source payload does not match the change delivery contract."
        ) from exc
    digest = sha256(canonical_json(source_payload))

    source = ingestion.lock_source(db, source_id)
    if source is None or source.checkpoint + 1 != sequence:
        db.commit()
        return Extraction(sequence, "advanced")
    if db.scalar(pending):
        db.commit()
        return Extraction(sequence, "held")

    original = db.scalar(
        select(m.IngestionReceipt)
        .join(m.ManagedDelivery, m.ManagedDelivery.receipt_id == m.IngestionReceipt.id)
        .where(
            m.IngestionReceipt.source_id == source_id,
            m.IngestionReceipt.sequence == sequence,
            m.ManagedDelivery.payload_sha256 == digest,
        )
    )
    if original:
        state = original.state.value
        db.commit()
        return Extraction(sequence, state)

    content = materialize(prior_snapshot(db, source), delivery, settings.key_column)
    receipt, created = ingestion.stage_submission(
        db,
        source,
        sequence,
        f"changes-{sequence}.csv",
        content,
    )
    if created:
        db.flush()
        upserts = sum(isinstance(change, Upsert) for change in delivery.changes)
        db.add(
            m.ManagedDelivery(
                receipt_id=receipt.id,
                payload_sha256=digest,
                payload=source_payload,
                upsert_count=upserts,
                delete_count=len(delivery.changes) - upserts,
            )
        )
    state = receipt.state.value
    db.commit()
    return Extraction(sequence, state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_id", type=UUID)
    parser.add_argument("--watch", action="store_true", help="Poll for deliveries continuously.")
    args = parser.parse_args()
    engine = build_engine(database_url())
    previous = None
    try:
        while True:
            with Session(engine) as db:
                result = extract_next(db, args.source_id)
            if not args.watch or result != previous:
                print(f"Sequence {result.sequence}: {result.state}.", flush=True)
                previous = result
            if not args.watch:
                return 0
            if result.state not in {"accepted", "advanced"}:
                time.sleep(5)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        return 130
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
