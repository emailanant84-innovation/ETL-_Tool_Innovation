import os
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from sqlalchemy.orm import Session
from test_release_verification import (
    create,
    git,
    run_batch,
    run_worker,
    upload_csv,
    verified_candidate,
)
from test_release_verification import repository as repository
from test_release_verification import requirement as requirement

from etl_workbench import models, script_execution, verify_release
from etl_workbench.git_source import GitSource, sha256

IMAGE_ID = os.environ.get("ETL_TEST_SPARK_IMAGE_ID")


def pin_script(client, feature_id, requirement_id, repo, source, *, runtime="python"):
    path = repo / "validate.py"
    path.write_text(source)
    git(repo, "add", path.name)
    git(repo, "commit", "-qm", "Add validation script")
    commit = git(repo, "rev-parse", "HEAD")
    return create(
        client,
        f"/features/{feature_id}/scripts",
        {
            "title": "Valid country data",
            "requirement_ids": [requirement_id],
            "program": {"runtime": runtime, "commit_sha": commit, "path": path.name},
        },
    )


def approve(client, script_id):
    response = client.post(f"/api/scripts/{script_id}/approve", headers=client.approver_headers)
    assert response.status_code == 204, response.text


def queue(client, endpoint, snapshot):
    response = client.post(endpoint, json={"snapshot": snapshot})
    assert response.status_code == 202, response.text
    return response.json()


def test_script_program_review_deduplication_and_historical_evidence(
    client, requirement, repository, monkeypatch
):
    monkeypatch.setenv("ETL_VALIDATION_IMAGE_ID", "sha256:" + "a" * 64)
    feature, technical, design = requirement
    repo, base = repository
    root = f"/api/features/{feature}"
    response = client.post(
        root + "/scripts",
        json={
            "title": "Design is outside requirements",
            "requirement_ids": [design],
            "program": {"runtime": "python", "commit_sha": base, "path": "examples/customers.csv"},
        },
    )
    assert response.status_code == 422
    source = "def validate(source_path):\n    return True\n"
    script = pin_script(client, feature, technical, repo, source)
    assert script["requirement_ids"] == [technical]
    assert script["source"] == source
    assert script["program"]["source_sha256"] == sha256(source.encode())
    assert script["program"]["approved_at"] is None
    assert client.post(f"/api/scripts/{script['id']}/approve").status_code == 409

    batch = upload_csv(client, feature, "country\nGB\n")
    endpoint = f"{root}/scripts/{script['id']}/executions"
    ref = {"kind": "landed", "id": batch["id"]}
    payload = {"snapshot": ref}
    assert client.post(endpoint, json=payload).status_code == 409
    approve(client, script["id"])
    approve(client, script["id"])
    shown = client.get(root).json()["scripts"][0]["program"]
    assert shown["approved_by"] == "test-approver"
    response = client.post(endpoint, json=payload, headers=client.approver_headers)
    assert response.status_code == 403
    other = create(client, "/features", {"title": "Other feature"})
    foreign = upload_csv(client, other["id"], "country\nUS\n")
    assert (
        client.post(
            endpoint, json={"snapshot": {"kind": "landed", "id": foreign["id"]}}
        ).status_code
        == 404
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(endpoint, json=payload), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 202]
    first, second = [response.json() for response in responses]
    assert first["id"] == second["id"]
    cancel = f"/api/script-executions/{first['id']}/cancel"
    assert client.post(cancel, headers=client.approver_headers).status_code == 403
    assert client.post(cancel).json()["state"] == "cancelled"
    assert client.post(cancel).status_code == 409
    selected = queue(client, endpoint, ref)
    (repo / "validate.py").write_text("raise RuntimeError('unpinned working tree')\n")

    def worker_result(directory, image, entrypoint, args):
        assert image == shown["image_id"]
        assert entrypoint == "/usr/bin/python3"
        assert args[-1] == "/workbench/snapshot.csv"
        assert (directory / "validation.py").read_text() == script["source"]
        assert (directory / "snapshot.csv").read_bytes() == b"country\nGB\n"
        return b"WORKBENCH_VALIDATION failed\n"

    monkeypatch.setattr(script_execution, "run_container", worker_result)
    with Session(client.app.state.engine) as db:
        result = script_execution.process_next(db, GitSource(repo))
        assert str(result.id) == selected["id"]
        assert result.outcome == models.RunOutcome.FAILED
    history = client.get(root + "/script-executions").json()["items"]
    assert [run["state"] for run in history] == ["succeeded", "cancelled"]
    assert history[0]["snapshot_sha256"] == batch["sha256"]
    assert history[0]["commit_sha"] == script["program"]["commit_sha"]
    assert history[0]["requested_by"] == "test-author"
    assert history[0]["outcome"] == "failed"
    assert client.get(root + "/runs").json() == []

    tampered = queue(client, endpoint, ref)
    with Session(client.app.state.engine) as db:
        db.get(models.RawBatch, UUID(batch["id"])).content = b"country\nUS\n"
        db.commit()
        result = script_execution.process_next(db, GitSource(repo))
        assert str(result.id) == tampered["id"]
        assert result.outcome == models.RunOutcome.BLOCKED
        assert result.detail == "The snapshot fingerprint has changed since queuing."


@pytest.mark.skipif(not IMAGE_ID, reason="Set ETL_TEST_SPARK_IMAGE_ID to a local Spark image.")
def test_development_worker_executes_python_and_pyspark_validation(
    client, requirement, repository, monkeypatch
):
    monkeypatch.setenv("ETL_VALIDATION_IMAGE_ID", IMAGE_ID)
    feature, technical, _ = requirement
    repo, commit = repository
    release = verified_candidate(client, feature, repo, commit, monkeypatch)
    batch = upload_csv(client, feature, "country\nGB\n")
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [{"country": "GB"}])
    curated = run_batch(client, release["id"], batch["id"], repo)
    root = f"/api/features/{feature}"
    scripts = [
        (
            "python",
            "import csv\n"
            "def validate(source_path):\n"
            "    with open(source_path) as source:\n"
            "        return list(csv.DictReader(source)) == [{'country': 'GB'}]\n",
            {"kind": "landed", "id": batch["id"]},
            batch["sha256"],
        ),
        (
            "pyspark",
            "def validate(spark, source_path):\n"
            "    rows = spark.read.json(source_path).collect()\n"
            "    return [row.country for row in rows] == ['GB']\n",
            {"kind": "curated", "id": curated.id},
            curated.output_sha256,
        ),
    ]
    for runtime, source, snapshot, digest in scripts:
        script = pin_script(client, feature, technical, repo, source, runtime=runtime)
        approve(client, script["id"])
        request = queue(client, f"{root}/scripts/{script['id']}/executions", snapshot)
        run_worker("--profile", "production")
        head = client.get(root + "/script-executions").json()["items"][0]
        assert head["id"] == request["id"] and head["state"] == "queued"
        run_worker()
        result = client.get(root + "/script-executions").json()["items"][0]
        assert result["id"] == request["id"]
        assert result["state"] == "succeeded", result
        assert result["outcome"] == "passed"
        assert result["snapshot_sha256"] == digest
