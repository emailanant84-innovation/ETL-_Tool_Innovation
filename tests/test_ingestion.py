from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from etl_workbench import ingestion


@pytest.fixture
def source(client: TestClient) -> tuple[str, str]:
    feature = client.post("/api/features", json={"title": "Incremental file feed"}).json()["id"]
    result = client.post(
        f"/api/features/{feature}/ingestion/sources",
        json={"name": "Customer feed", "initial_checkpoint": 100},
    )
    assert result.status_code == 201, result.text
    return feature, result.json()["id"]


def submit(client, source_id, sequence, content, filename="feed.csv"):
    return client.post(
        f"/api/ingestion/sources/{source_id}/batches",
        params={"sequence": sequence, "filename": filename},
        headers={"Content-Type": "text/csv"},
        content=content.encode(),
    )


def checkpoint(client, source_id):
    return client.get(f"/api/ingestion/sources/{source_id}").json()


def review(client, receipt_id, approve, note):
    return client.post(
        f"/api/ingestion/receipts/{receipt_id}/review",
        json={"approve": approve, "note": note},
    )


def preview(client, receipt_id):
    result = client.get(f"/api/ingestion/receipts/{receipt_id}/preview")
    assert result.status_code == 200, result.text
    return result.json()


def test_incremental_upload_replays_and_holds_schema_changes(client: TestClient, source):
    feature, source_id = source
    initial = "id,country,obsolete\nC-001,GB,x\n"
    assert submit(client, source_id, 102, initial).status_code == 409
    first = submit(client, source_id, 101, initial)
    assert first.status_code == 201
    receipt = first.json()
    assert receipt["state"] == "accepted"
    replay = submit(client, source_id, 101, initial, "copied.csv")
    assert replay.status_code == 200
    assert replay.json() == receipt
    assert submit(client, source_id, 101, initial.replace("GB", "IN")).status_code == 409

    changed = "country,id,segment\nCA,C-002,retail\n"
    held_response = submit(client, source_id, 102, changed)
    assert held_response.status_code == 202
    held = held_response.json()
    assert held["raw_batch_id"] is None
    assert held["schema_id"] is None
    assert held["state"] == "held"
    assert held["drift"] == {"added": ["segment"], "removed": ["obsolete"], "reordered": True}
    assert preview(client, held["id"])["rows"] == [["CA", "C-002", "retail"]]
    assert checkpoint(client, source_id)["source"]["checkpoint"] == 101
    pipeline = client.get(f"/api/features/{feature}/pipeline").json()
    assert len(pipeline["batches"]) == 1
    assert submit(client, source_id, 103, changed).status_code == 409
    assert submit(client, source_id, 102, changed.replace("CA", "IN")).status_code == 409

    assert review(client, held["id"], True, " ").status_code == 422
    approved = review(client, held["id"], True, "Confirmed the revised delivery contract.")
    assert approved.status_code == 200
    landed = approved.json()
    assert landed["state"] == "accepted"
    assert landed["raw_batch_id"]
    assert preview(client, held["id"])["rows"] == [["CA", "C-002", "retail"]]
    assert review(client, held["id"], True, "Retry").json() == landed
    state = checkpoint(client, source_id)
    assert state["source"]["checkpoint"] == 102
    assert [schema["version"] for schema in state["schemas"]] == [2, 1]
    assert state["schemas"][0]["id"] == landed["schema_id"]

    # A new source position can intentionally carry the same immutable bytes.
    new_position = submit(client, source_id, 103, changed)
    assert new_position.status_code == 201
    assert new_position.json()["raw_batch_id"] == landed["raw_batch_id"]
    assert new_position.json()["id"] != landed["id"]
    assert checkpoint(client, source_id)["source"]["checkpoint"] == 103
    assert len(client.get(f"/api/features/{feature}/pipeline").json()["batches"]) == 2


def test_rejected_schema_leaves_checkpoint_open_for_corrected_file(client: TestClient, source):
    _, source_id = source
    assert submit(client, source_id, 101, "id,country\nC-001,GB\n").status_code == 201
    held = submit(client, source_id, 102, "country\nCA\n").json()
    rejected = review(client, held["id"], False, "Required identifier is missing.").json()
    assert rejected["state"] == "rejected"
    assert checkpoint(client, source_id)["source"]["checkpoint"] == 101
    assert preview(client, held["id"])["rows"] == [["CA"]]
    assert submit(client, source_id, 102, "country\nCA\n").json()["state"] == "rejected"
    assert review(client, held["id"], True, "Conflicting decision").status_code == 409

    corrected = submit(client, source_id, 102, "id,country\nC-002,CA\n")
    assert corrected.status_code == 201
    state = checkpoint(client, source_id)
    assert state["source"]["checkpoint"] == 102
    assert len(state["schemas"]) == 1
    assert [item["state"] for item in state["receipts"] if item["sequence"] == 102].count(
        "accepted"
    ) == 1


def test_concurrent_replays_land_one_receipt(client: TestClient, source):
    feature, source_id = source
    with ThreadPoolExecutor(max_workers=2) as workers:
        requests = [workers.submit(submit, client, source_id, 101, "id\nC-001\n") for _ in range(2)]
        outcomes = [request.result() for request in requests]
    assert sorted(response.status_code for response in outcomes) == [200, 201]
    assert outcomes[0].json() == outcomes[1].json()
    assert len(checkpoint(client, source_id)["receipts"]) == 1
    assert len(client.get(f"/api/features/{feature}/pipeline").json()["batches"]) == 1


def test_staged_batch_and_checkpoint_roll_back_together(client: TestClient, source, monkeypatch):
    feature, source_id = source
    original = ingestion.stage_raw_batch

    def fail_after_staging(db, batch):
        original(db, batch)
        raise RuntimeError("simulated failure after batch staging")

    with monkeypatch.context() as patch:
        patch.setattr(ingestion, "stage_raw_batch", fail_after_staging)
        with pytest.raises(RuntimeError, match="simulated failure"):
            submit(client, source_id, 101, "id\nC-001\n")

    state = checkpoint(client, source_id)
    assert UUID(state["source"]["id"]) == UUID(source_id)
    assert state["source"]["checkpoint"] == 100
    assert state["receipts"] == state["schemas"] == []
    assert client.get(f"/api/features/{feature}/pipeline").json()["batches"] == []
    assert submit(client, source_id, 101, "id\nC-001\n").status_code == 201
