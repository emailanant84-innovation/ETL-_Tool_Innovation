import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_release_verification import (
    approved_quality_release,
    create,
    create_quality_policy,
    run_batch,
    upload_csv,
)
from test_release_verification import repository as repository

from etl_workbench import models, verify_release
from etl_workbench.git_source import sha256
from etl_workbench.iceberg_store import IcebergStore, table_name
from etl_workbench.lakehouse import sync_feature

pytest.importorskip("pyiceberg")


def test_iceberg_archive_preserves_lineage_history_and_recovers_unrecorded_commit(
    client: TestClient,
    repository: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    repo, commit = repository
    feature = create(client, "/features", {"title": "Customer lakehouse"})["id"]
    feature_id = UUID(feature)
    root = tmp_path / "lakehouse"
    monkeypatch.setenv("ETL_LAKEHOUSE_DIR", str(root))
    store = IcebergStore(root)
    policy = create_quality_policy(
        client,
        feature,
        [
            {
                "key": "country",
                "title": "Country check",
                "kind": "allowed_values",
                "column": "country",
                "severity": "warning",
                "allowed_values": ["GB", "IN"],
            },
        ],
    )
    release, passed = approved_quality_release(client, feature, repo, commit, policy, monkeypatch)
    assert passed == "passed"
    original = "customer_id,country\r\n C-001 ,ca\r\n"
    first = upload_csv(client, feature, original)
    second = upload_csv(client, feature, "customer_id,country,segment\nC-002,in,retail\n")
    endpoint = f"/api/features/{feature}/lakehouse"

    monkeypatch.setattr(
        verify_release,
        "container_rows",
        lambda *_: [{"customer_id": "C-001", "country": "CA", "active": True}],
    )
    run = run_batch(client, release["id"], first["id"], repo)
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [])
    empty = run_batch(client, release["id"], second["id"], repo)

    def fail(*_):
        raise verify_release.VerificationError("Expected fixture failure.")

    monkeypatch.setattr(verify_release, "container_rows", fail)
    failed = run_batch(client, release["id"], second["id"], repo)

    before = client.get(endpoint).json()
    assert before["pending_raw"] == 2
    assert before["pending_curated"] == 2
    assert before["latest_published_run_id"] == empty.id

    raw_name = table_name(feature_id, raw=True)
    with store.writer() as catalog:
        original_snapshot = store.append(
            catalog,
            raw_name,
            "raw:" + first["id"],
            sha256(original.encode()),
            [{"customer_id": " C-001 ", "country": "ca"}],
            source_csv=original.encode(),
        )
    execution = subprocess.run(
        [sys.executable, "-m", "etl_workbench.lakehouse", feature],
        capture_output=True,
        text=True,
        check=False,
    )
    assert execution.returncode == 0, execution.stderr
    assert "Recorded 2 raw and 2 curated Iceberg snapshots." in execution.stdout
    with Session(client.app.state.engine) as db:
        assert sync_feature(db, store, feature_id) == (0, 0)
        archived = db.scalars(select(models.LakehouseDataset)).all()
        assert len(archived) == 4

    result = client.get(endpoint).json()
    assert result["pending_raw"] == result["pending_curated"] == 0
    raw = {row["raw_batch_id"]: row for row in result["datasets"] if row["kind"] == "raw"}
    curated = {
        row["pipeline_run_id"]: row for row in result["datasets"] if row["kind"] == "curated"
    }
    assert failed.id not in curated
    assert raw[first["id"]]["snapshot_id"] == str(original_snapshot)
    assert raw[second["id"]]["columns"] == ["customer_id", "country", "segment"]
    assert curated[run.id]["input_dataset_id"] == raw[first["id"]]["id"]
    assert curated[run.id]["release_id"] == release["id"]
    assert curated[run.id]["git_commit"] == commit
    assert curated[empty.id]["input_dataset_id"] == raw[second["id"]]["id"]
    quality = client.get(f"/api/features/{feature}/quality/results").json()
    finding = next(row for row in quality if row["pipeline_run_id"] == run.id)
    assert finding["raw_dataset_id"] == raw[first["id"]]["id"]
    assert finding["curated_dataset_id"] == curated[run.id]["id"]

    with store.writer() as catalog:
        physical = catalog.load_table(raw_name)
        assert len(physical.snapshots()) == 2
        from pyiceberg.expressions import EqualTo

        data = (
            physical.scan(
                snapshot_id=original_snapshot,
                row_filter=EqualTo("row_number", 0),
                selected_fields=("source_csv",),
            )
            .to_arrow()
            .to_pylist()
        )
        assert data == [{"source_csv": original.encode()}]
        assert len(catalog.load_table(table_name(feature_id, raw=False)).snapshots()) == 2

    for dataset, rows in [
        (raw[first["id"]], [[" C-001 ", "ca"]]),
        (raw[second["id"]], [["C-002", "in", "retail"]]),
        (curated[run.id], [["C-001", "CA", True]]),
        (curated[empty.id], []),
    ]:
        preview = client.get(f"/api/lakehouse/datasets/{dataset['id']}/preview")
        assert preview.status_code == 200, preview.text
        assert preview.json()["rows"] == rows

    monkeypatch.setenv("ETL_LAKEHOUSE_DIR", str(tmp_path / "other"))
    wrong = client.get(f"/api/lakehouse/datasets/{raw[first['id']]['id']}/preview")
    assert wrong.status_code == 409
