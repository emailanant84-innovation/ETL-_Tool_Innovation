"""Local Apache Iceberg catalog and immutable artifact scans."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from etl_workbench.git_source import sha256
from etl_workbench.release_contract import canonical_json

if TYPE_CHECKING:
    from pyiceberg.catalog import Catalog

ARTIFACT = "workbench.artifact"
DIGEST = "workbench.sha256"
INPUT_SNAPSHOT = "workbench.input-snapshot"


class LakehouseError(RuntimeError):
    pass


def configured_root() -> Path | None:
    root = os.environ.get("ETL_LAKEHOUSE_DIR")
    return Path(root).expanduser().resolve() if root else None


def table_name(feature_id: UUID, *, raw: bool) -> str:
    return f"workbench.{'raw' if raw else 'curated'}_{feature_id.hex}"


class IcebergStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.identity = sha256(self.root.as_uri().encode())

    def catalog(self) -> Catalog:
        try:
            from pyiceberg.catalog import load_catalog
        except ImportError as exc:
            raise LakehouseError(
                "Install the lakehouse dependencies with uv sync --group lakehouse."
            ) from exc
        return load_catalog(
            "workbench",
            type="sql",
            uri=f"sqlite:///{self.root / 'catalog.sqlite3'}",
            warehouse=(self.root / "warehouse").as_uri(),
        )

    @contextmanager
    def writer(self) -> Iterator[Catalog]:
        import fcntl

        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.root / ".sync.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with closing(self.catalog()) as catalog:
                catalog.create_namespace_if_not_exists("workbench")
                yield catalog

    def append(
        self,
        catalog: Catalog,
        name: str,
        artifact_key: str,
        digest: str,
        rows: list[dict],
        *,
        source_csv: bytes | None = None,
        input_snapshot: int | None = None,
    ) -> int:
        import pyarrow as pa
        from pyiceberg.schema import Schema
        from pyiceberg.types import BinaryType, LongType, NestedField, StringType

        table = catalog.create_table_if_not_exists(
            name,
            schema=Schema(
                NestedField(1, "artifact_key", StringType(), required=True),
                NestedField(2, "row_number", LongType(), required=True),
                NestedField(3, "record_json", StringType()),
                NestedField(4, "source_csv", BinaryType()),
            ),
        )
        properties = {ARTIFACT: artifact_key, DIGEST: digest}
        if input_snapshot is not None:
            properties[INPUT_SNAPSHOT] = str(input_snapshot)

        for snapshot in reversed(table.snapshots()):
            summary = snapshot.summary.additional_properties if snapshot.summary else {}
            if summary.get(ARTIFACT) == artifact_key:
                if any(summary.get(key) != value for key, value in properties.items()):
                    raise LakehouseError(
                        "The Iceberg artifact conflicts with its application fingerprint."
                    )
                return snapshot.snapshot_id

        # A manifest row preserves the source CSV and gives empty outputs a snapshot.
        records = [{"artifact_key": artifact_key, "row_number": 0, "source_csv": source_csv}]
        records.extend(
            {
                "artifact_key": artifact_key,
                "row_number": number,
                "record_json": canonical_json(row).decode(),
            }
            for number, row in enumerate(rows, start=1)
        )
        table.append(
            pa.Table.from_pylist(records, schema=table.schema().as_arrow()),
            snapshot_properties=properties,
        )
        return table.current_snapshot().snapshot_id

    def preview(
        self,
        name: str,
        snapshot_id: int,
        artifact_key: str,
        digest: str,
        limit: int,
    ) -> list[dict]:
        if not (self.root / "catalog.sqlite3").is_file():
            raise LakehouseError("The configured Iceberg catalog is unavailable.")
        with closing(self.catalog()) as catalog:
            from pyiceberg.exceptions import NoSuchTableError
            from pyiceberg.expressions import And, EqualTo, GreaterThan, LessThanOrEqual

            try:
                table = catalog.load_table(name)
            except NoSuchTableError as exc:
                raise LakehouseError("The recorded Iceberg table is unavailable.") from exc
            snapshot = table.snapshot_by_id(snapshot_id)
            summary = (
                snapshot.summary.additional_properties if snapshot and snapshot.summary else {}
            )
            if summary.get(ARTIFACT) != artifact_key or summary.get(DIGEST) != digest:
                raise LakehouseError(
                    "The recorded Iceberg snapshot is missing or has a different fingerprint."
                )

            data = (
                table.scan(
                    snapshot_id=snapshot_id,
                    row_filter=And(
                        EqualTo("artifact_key", artifact_key),
                        GreaterThan("row_number", 0),
                        LessThanOrEqual("row_number", limit),
                    ),
                    selected_fields=("row_number", "record_json"),
                )
                .to_arrow()
                .to_pylist()
            )
            return [
                json.loads(item["record_json"])
                for item in sorted(data, key=lambda row: row["row_number"])
            ]
