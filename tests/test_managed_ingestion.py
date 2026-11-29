import subprocess
import sys
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from etl_workbench import extract_source
from etl_workbench.git_source import sha256
from etl_workbench.release_contract import canonical_json

COLUMNS = ["customer_id", "country"]
SETTINGS = {
    "connection_key": "CUSTOMERS",
    "schema_name": "public",
    "table_name": "customer_changes",
    "key_column": "customer_id",
}


def change(key, country, **fields):
    return {
        "op": "upsert",
        "key": key,
        "values": {"customer_id": key, "country": country, **fields},
    }


def managed_source(client, **settings):
    feature = client.post("/api/features", json={"title": "Customer feed"}).json()["id"]
    response = client.post(
        f"/api/features/{feature}/ingestion/sources",
        json={
            "name": "Customer database",
            "managed": {**SETTINGS, **settings},
        },
    )
    assert response.status_code == 201, response.text
    return feature, response.json()["id"]


def pull(client, source_id):
    with Session(client.app.state.engine) as db:
        return extract_source.extract_next(db, UUID(source_id))


def source_state(client, source_id):
    return client.get(f"/api/ingestion/sources/{source_id}").json()


def rows(client, receipt):
    result = client.get(f"/api/ingestion/receipts/{receipt['id']}/preview")
    assert result.status_code == 200, result.text
    return result.json()["rows"]


def test_managed_changes_update_and_delete_keys_and_hold_schema_drift(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    feature, source = managed_source(client)
    payloads = {
        1: {"columns": COLUMNS, "changes": [change("C-2", "GB"), change("C-1", "IN")]},
        2: {
            "columns": COLUMNS,
            "changes": [
                change("C-2", "CA"),
                {"op": "delete", "key": "C-1"},
                {"op": "delete", "key": "absent"},
            ],
        },
        3: {"columns": [*COLUMNS, "segment"], "changes": [change("C-3", "GB", segment="retail")]},
    }
    queries = []

    def fetch(_settings, sequence):
        queries.append(sequence)
        return payloads.get(sequence)

    monkeypatch.setattr(extract_source, "fetch_delivery", fetch)
    refused = client.post(
        f"/api/ingestion/sources/{source}/batches?sequence=1&filename=manual.csv",
        headers={"Content-Type": "text/csv"},
        content="customer_id,country\nC-1,IN\n",
    )
    assert refused.status_code == 409
    assert pull(client, source) == extract_source.Extraction(1, "accepted")
    assert pull(client, source) == extract_source.Extraction(2, "accepted")
    state = source_state(client, source)
    current, original = state["receipts"]
    assert rows(client, current) == [["C-2", "CA"]]
    assert rows(client, original) == [["C-1", "IN"], ["C-2", "GB"]]
    assert current["managed_delivery"] == {
        "payload_sha256": sha256(canonical_json(payloads[2])),
        "upsert_count": 1,
        "delete_count": 2,
    }
    changes = client.get(f"/api/ingestion/receipts/{current['id']}/changes")
    assert changes.status_code == 200, changes.text
    assert changes.json() == payloads[2]

    assert pull(client, source) == extract_source.Extraction(3, "held")
    assert pull(client, source) == extract_source.Extraction(3, "held")
    assert queries == [1, 2, 3]
    state = source_state(client, source)
    held = state["receipts"][0]
    assert state["source"]["checkpoint"] == 2
    assert held["raw_batch_id"] is None
    assert rows(client, held) == [["C-2", "CA", ""], ["C-3", "GB", "retail"]]
    assert len(client.get(f"/api/features/{feature}/pipeline").json()["batches"]) == 2

    rejected = client.post(
        f"/api/ingestion/receipts/{held['id']}/review",
        json={
            "approve": False,
            "note": "Wait for approved values.",
        },
    )
    assert rejected.status_code == 200, rejected.text
    assert pull(client, source) == extract_source.Extraction(3, "rejected")
    assert len(source_state(client, source)["receipts"]) == 3
    payloads[3]["changes"][0] = change("C-3", "GB", segment="local")
    assert pull(client, source) == extract_source.Extraction(3, "held")
    revised = source_state(client, source)["receipts"][0]
    approved = client.post(
        f"/api/ingestion/receipts/{revised['id']}/review",
        json={
            "approve": True,
            "note": "Accepted segment column after review.",
        },
    )
    assert approved.status_code == 200, approved.text
    assert pull(client, source) == extract_source.Extraction(4, "idle")
    state = source_state(client, source)
    assert state["source"]["checkpoint"] == 3
    assert state["schemas"][0]["columns"] == [*COLUMNS, "segment"]
    assert rows(client, approved.json()) == [["C-2", "CA", ""], ["C-3", "GB", "local"]]


def test_invalid_managed_delivery_rolls_back_and_can_resume(client, monkeypatch):
    _, source = managed_source(client)
    invalid = change("C-1", "IN")
    invalid["values"]["customer_id"] = "C-2"
    monkeypatch.setattr(
        extract_source,
        "fetch_delivery",
        lambda *_: {"columns": COLUMNS, "changes": [invalid]},
    )
    with pytest.raises(extract_source.ExtractionError, match="row key"):
        pull(client, source)
    state = source_state(client, source)
    assert state["source"]["checkpoint"] == 0
    assert state["receipts"] == state["schemas"] == []
    monkeypatch.setattr(
        extract_source,
        "fetch_delivery",
        lambda *_: {"columns": COLUMNS, "changes": [change("C-1", "IN")]},
    )
    assert pull(client, source) == extract_source.Extraction(1, "accepted")


def test_postgres_worker_reads_only_next_delivery(client: TestClient, postgres_feed):
    schema, send = postgres_feed
    feature, source = managed_source(client, schema_name=schema)
    send(2, {"columns": COLUMNS, "changes": [{"op": "delete", "key": "C-1"}, change("C-2", "MX")]})

    def worker(message):
        command = subprocess.run(
            [sys.executable, "-m", "etl_workbench.extract_source", source],
            capture_output=True,
            text=True,
            check=False,
        )
        assert command.returncode == 0, command.stderr
        assert message in command.stdout

    worker("Sequence 1: idle")
    send(1, {"columns": COLUMNS, "changes": [change("C-1", "IN")]})
    worker("Sequence 1: accepted")
    worker("Sequence 2: accepted")
    worker("Sequence 3: idle")
    state = source_state(client, source)
    assert state["source"]["checkpoint"] == 2
    assert rows(client, state["receipts"][0]) == [["C-2", "MX"]]
    assert len(client.get(f"/api/features/{feature}/pipeline").json()["batches"]) == 2
