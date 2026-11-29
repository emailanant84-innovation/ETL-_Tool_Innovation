import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from etl_workbench import execution_queue, models, pipeline, scheduler, verify_release
from etl_workbench.git_source import GitSource, sha256
from etl_workbench.mapping_engine import MAX_CSV_BYTES, parse_csv
from etl_workbench.release_contract import RowFingerprint, canonical_json

IMAGE_ID = os.environ.get("ETL_TEST_SPARK_IMAGE_ID")
JOB = "examples/normalize_customers.py"
FIXTURE = "examples/customers.csv"
EXPECTED = "examples/customers.expected.jsonl"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Workbench Test",
            "-c",
            "user.email=test@example.invalid",
            *args,
        ],
        text=True,
    ).strip()


def create(client: TestClient, path: str, payload: dict) -> dict:
    response = client.post("/api" + path, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    repo = tmp_path / "git-fixtures"
    repo.mkdir()
    git(repo, "init", "-q")
    shutil.copytree("examples", repo / "examples")
    (repo / "linked.py").symlink_to(JOB)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Initial pipeline")
    monkeypatch.setenv("ETL_GIT_REPOSITORY", str(repo))
    return repo, git(repo, "rev-parse", "HEAD")


@pytest.fixture
def requirement(client: TestClient) -> tuple[str, str, str]:
    feature = create(client, "/features", {"title": "Normalize customers"})
    story = create(client, f"/features/{feature['id']}/stories", {"title": "Clean customer feed"})
    path = f"/stories/{story['id']}/subtasks"
    req = create(client, path, {"title": "Uppercase country", "kind": "technical_requirement"})
    design = create(client, path, {"title": "Choose output schema", "kind": "design"})
    return feature["id"], req["id"], design["id"]


def create_candidate(client: TestClient, feature_id: str, commit: str, **updates) -> dict:
    return create(
        client,
        f"/features/{feature_id}/releases",
        {
            "version": "0.2.0",
            "commit_sha": commit,
            "job_path": JOB,
            "input_path": FIXTURE,
            "expected_path": EXPECTED,
            "image_id": IMAGE_ID or ("sha256:" + "a" * 64),
            **updates,
        },
    )


def approve(client, release: dict) -> dict:
    response = client.post(
        f"/api/releases/{release['id']}/approve",
        headers=client.approver_headers,
        json={
            "manifest_sha256": release["manifest_sha256"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_code_links_pin_the_exact_commit_and_only_accept_requirement_ranges(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
):
    feature_id, req_id, design_id = requirement
    repo, sha = repository
    payload = {"commit_sha": sha, "path": JOB, "start_line": 1, "end_line": 1}
    path = f"/requirements/{req_id}/code-links"
    link = create(client, path, payload)
    assert client.post("/api" + path, json=payload).status_code == 409
    for replacement in [
        {"commit_sha": "HEAD"},
        {"end_line": 100},
        {"path": "../unrelated.py"},
        {"path": "linked.py"},
    ]:
        assert client.post("/api" + path, json={**payload, **replacement}).status_code == 422
    assert client.post(f"/api/requirements/{design_id}/code-links", json=payload).status_code == 422

    (repo / JOB).write_text("print('new branch content')\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Edit linked code")
    preview = client.get(f"/api/code-links/{link['id']}").json()
    assert preview["source"] == "from pyspark.sql import functions as F"
    assert preview["commit_sha"] == sha
    feature = client.get(f"/api/features/{feature_id}").json()
    subtasks = {item["id"]: item for item in feature["stories"][0]["subtasks"]}
    assert subtasks[req_id]["code_links"] == [link]
    assert subtasks[design_id]["code_links"] == []


def test_approval_freezes_manifest_and_verification_records_outcomes(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    feature_id, req_id, _ = requirement
    repo, sha = repository
    link_path = f"/requirements/{req_id}/code-links"
    link = create(
        client,
        link_path,
        {
            "commit_sha": sha,
            "path": JOB,
            "start_line": 1,
            "end_line": 1,
        },
    )
    candidate = create_candidate(client, feature_id, sha)
    release_id = UUID(candidate["id"])
    manifest = candidate["manifest"]
    assert manifest["requirements"][0]["code_links"] == [link]
    assert candidate["approved_at"] is None
    assert candidate["authorization"]["submitter"]["username"] == "test-author"
    assert candidate["authorization"]["approver"] is None
    assert (
        client.post(
            f"/api/releases/{release_id}/approve",
            json={"manifest_sha256": candidate["manifest_sha256"]},
        ).status_code
        == 403
    )
    assert "mapping" not in manifest
    assert sha256(canonical_json(manifest)) == candidate["manifest_sha256"]
    assert (
        client.post(
            f"/api/releases/{release_id}/approve",
            headers=client.approver_headers,
            json={
                "manifest_sha256": "0" * 64,
            },
        ).status_code
        == 409
    )
    with Session(client.app.state.engine) as db:
        release = db.get(models.Release, release_id)
        with pytest.raises(verify_release.VerificationError, match="Approve"):
            verify_release.verify(db, release, GitSource(repo))

    approval = approve(client, candidate)
    assert approval["approved_at"]
    assert approval["authorization"]["approver"]["username"] == "test-approver"
    assert approval["authorization"]["approved_manifest_sha256"] == candidate["manifest_sha256"]
    assert approve(client, candidate)["approved_at"] == approval["approved_at"]
    create(client, link_path, {"commit_sha": sha, "path": JOB, "start_line": 1, "end_line": 2})
    fetched = client.get(f"/api/features/{feature_id}/releases").json()[0]
    assert fetched["manifest"] == manifest

    for expected_outcome, fingerprint in [
        ("failed", RowFingerprint(2, "0" * 64)),
        ("passed", RowFingerprint(2, manifest["expected_rows_sha256"])),
    ]:
        monkeypatch.setattr(
            verify_release, "container_result", lambda _dir, _image, result=fingerprint: result
        )
        with Session(client.app.state.engine) as db:
            check = verify_release.verify(db, db.get(models.Release, release_id), GitSource(repo))
            assert check.outcome.value == expected_outcome
    checks = client.get(f"/api/features/{feature_id}/releases").json()[0]["checks"]
    assert {check["outcome"] for check in checks} == {"failed", "passed"}
    assert all(check["actual_rows"] == 2 for check in checks)


def test_legacy_approval_needs_new_independent_review(client, repository, requirement, monkeypatch):
    feature_id, _, _ = requirement
    repo, commit = repository
    release = approve(client, create_candidate(client, feature_id, commit))
    release_id = UUID(release["id"])
    manifest = release["manifest"]
    fixture = RowFingerprint(manifest["expected_rows"], manifest["expected_rows_sha256"])
    monkeypatch.setattr(verify_release, "container_result", lambda *_: fixture)
    with Session(client.app.state.engine) as db:
        check = verify_release.verify(db, db.get(models.Release, release_id), GitSource(repo))
        assert check.outcome == models.VerificationOutcome.PASSED
        db.execute(
            delete(models.ReleaseAuthorization).where(
                models.ReleaseAuthorization.release_id == release_id,
            )
        )
        db.commit()
        legacy = db.get(models.Release, release_id)
        with pytest.raises(verify_release.VerificationError, match="independent reviewer"):
            verify_release.approved_manifest(legacy)

    pipeline_path = f"/api/features/{feature_id}/pipeline"
    release_path = f"/api/releases/{release_id}"
    assert client.get(pipeline_path).json()["eligible_releases"] == []
    approval = client.post(
        release_path + "/approve",
        headers=client.approver_headers,
        json={"manifest_sha256": release["manifest_sha256"]},
    )
    assert approval.status_code == 409
    assert client.post(release_path + "/submit", headers=client.approver_headers).status_code == 403
    response = client.post(release_path + "/submit")
    assert response.status_code == 200, response.text
    submitted = response.json()
    assert submitted["approved_at"] is None
    assert submitted["authorization"]["legacy_approved_at"] == release["approved_at"]
    assert submitted["manifest_sha256"] == release["manifest_sha256"]
    assert len(submitted["checks"]) == 1
    assert client.post(release_path + "/submit").status_code == 409
    assert client.get(pipeline_path).json()["eligible_releases"] == []
    approve(client, submitted)
    assert client.get(pipeline_path).json()["eligible_releases"] == [
        {"id": release["id"], "version": release["version"]}
    ]


@pytest.mark.skipif(
    not IMAGE_ID,
    reason="Configure the Spark image and PostgreSQL test source to run the integration.",
)
def test_approved_pyspark_release_matches_csv_fixture(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
    postgres_feed,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    feature_id, technical_requirement, _ = requirement
    repo, sha = repository
    reference = create_reference_version(client, feature_id, "v1", "mx")
    mapping = create_country_mapping(client, feature_id, "v1", reference["id"])
    policy = create_quality_policy(
        client,
        feature_id,
        [
            {
                "key": "expected-country",
                "title": "Expected country",
                "kind": "allowed_values",
                "column": "country",
                "severity": "warning",
                "allowed_values": ["GB", "IN"],
            },
        ],
    )
    draft = create(
        client,
        f"/features/{feature_id}/code-drafts",
        {
            "title": "Approved PySpark job",
            "job_path": JOB,
            "base_commit": sha,
        },
    )
    saved = create(
        client,
        f"/code-drafts/{draft['id']}/commits",
        {
            "expected_head": draft["head"],
            "source": "# Verified pipeline draft\n" + draft["source"],
            "message": "Record mapped customer transformation",
        },
    )
    candidate = create_candidate(
        client,
        feature_id,
        saved["head"],
        mapping_id=mapping["id"],
        quality_policy_id=policy["id"],
    )
    approval = approve(client, candidate)
    requested = client.post(f"/api/releases/{approval['id']}/verification-requests")
    assert requested.status_code == 202, requested.text
    run_worker()
    results = execution_requests(client, feature_id, "verification")
    assert results[0]["id"] == requested.json()["id"]
    assert results[0]["state"] == "succeeded", results[0]["detail"]
    check_id = results[0]["release_check_id"]

    schema, send = postgres_feed
    source = create(
        client,
        f"/features/{feature_id}/ingestion/sources",
        {
            "name": "Customer source",
            "managed": {
                "connection_key": "CUSTOMERS",
                "schema_name": schema,
                "table_name": "customer_changes",
                "key_column": "customer_id",
            },
        },
    )
    send(
        1,
        {
            "columns": ["customer_id", "country"],
            "changes": [
                {
                    "op": "upsert",
                    "key": "C-007",
                    "values": {"customer_id": "C-007", "country": "ca"},
                }
            ],
        },
    )
    extracted = subprocess.run(
        [sys.executable, "-m", "etl_workbench.extract_source", source["id"]],
        capture_output=True,
        text=True,
        check=False,
    )
    assert extracted.returncode == 0, extracted.stderr
    intake = client.get(f"/api/ingestion/sources/{source['id']}").json()
    assert intake["source"]["checkpoint"] == 1
    batch = {"id": intake["receipts"][0]["raw_batch_id"]}
    assert (
        client.post(
            f"/api/features/{feature_id}/pipeline/requests",
            json={"release_id": approval["id"], "batch_id": batch["id"]},
        ).status_code
        == 202
    )
    run_worker()
    manual = execution_requests(client, feature_id, "batch")[0]
    assert manual["state"] == "succeeded", manual["detail"]
    plan = save_schedule(
        client, feature_id, approval["id"], source_batch_id=batch["id"], enabled=False
    )
    request = create(client, f"/features/{feature_id}/schedule/queue", {})
    assert request["status"] == "queued"
    run_worker()
    state = client.get(f"/api/features/{feature_id}/pipeline").json()
    run = state["runs"][0]
    assert run["verification_id"] == check_id
    assert run["id"] > manual["pipeline_run_id"]
    assert run["output_rows"] == 1
    assert run["mapping_version"] == "Customer fields · v1"
    queue = client.get(f"/api/features/{feature_id}/schedule").json()
    assert queue["schedule"]["id"] == plan["id"]
    assert queue["dispatches"][0]["pipeline_run_id"] == run["id"]
    assert queue["dispatches"][0]["status"] == "succeeded"
    assert state["latest_published_run_id"] == run["id"]
    output = client.get(f"/api/pipeline/runs/{run['id']}/output").json()
    assert dict(zip(output["columns"], output["rows"][0], strict=True)) == {
        "customer_id": "C-007",
        "country": "MX",
    }

    preview = client.get(f"/api/mappings/{mapping['id']}/preview", params={"batch_id": batch["id"]})
    assert preview.json()["rows"][0] == ["C-007", "mx"]

    findings = [
        item
        for item in client.get(f"/api/features/{feature_id}/quality/results").json()
        if item["pipeline_run_id"] == run["id"]
    ]
    assert len(findings) == 1
    assert findings[0]["severity"] == "warning"
    assert findings[0]["finding_state"] == "open"
    assert findings[0]["pipeline_run_id"] == run["id"]
    assert findings[0]["sample_rows"] == [1]

    remote = tmp_path / "review.git"
    git(repo, "init", "--bare", "--initial-branch=integration", str(remote))
    git(repo, "remote", "add", "release-review", str(remote))
    git(repo, "push", "release-review", f"{sha}:refs/heads/integration")
    monkeypatch.setenv("ETL_GIT_REVIEW_REMOTE", "release-review")
    monkeypatch.setenv("ETL_GIT_REVIEW_TARGET", "integration")
    delivery = f"/api/releases/{approval['id']}/delivery"
    published = client.post(delivery + "/review")
    assert published.status_code == 200, published.text
    head = saved["head"]
    git(repo, "push", "release-review", f"{head}:refs/heads/integration")
    promoted = client.post(delivery + "/promote")
    assert promoted.status_code == 200, promoted.text
    promotion = promoted.json()["promotion"]
    assert promotion["verification_id"] == check_id
    assert git(remote, "rev-parse", f"refs/tags/{promotion['tag']}^{{}}") == head

    production = f"/api/features/{feature_id}/production"
    deployed = client.post(production + "/deployments", json={"release_id": approval["id"]})
    assert deployed.status_code == 201, deployed.text
    deployment = deployed.json()
    assert deployment["tag_sha"] == promotion["tag_sha"]
    queued = client.post(
        production + "/requests",
        json={"deployment_id": deployment["id"], "batch_id": batch["id"]},
    )
    assert queued.status_code == 202, queued.text
    run_worker("--profile", "production")
    production_state = client.get(production).json()
    production_run = production_state["runs"][0]
    assert production_run["status"] == "succeeded", production_run["detail"]
    assert production_run["deployment_id"] == deployment["id"]
    assert production_run["verification_id"] == check_id
    assert production_state["latest_published_run_id"] == production_run["id"]
    assert (
        client.get(f"/api/features/{feature_id}/pipeline").json()["latest_published_run_id"]
        == run["id"]
    )
    production_output = client.get(f"/api/pipeline/runs/{production_run['id']}/output").json()
    assert production_output == output
    findings = client.get(f"/api/features/{feature_id}/quality/results").json()
    assert any(finding["deployment_id"] == deployment["id"] for finding in findings)

    schedule_path = f"/api/features/{feature_id}/schedule"
    scope = {"profile": "production"}
    scheduled = client.put(
        schedule_path,
        params=scope,
        json={"interval_minutes": 60, "source_batch_id": batch["id"]},
    )
    assert scheduled.status_code == 200, scheduled.text
    with Session(client.app.state.engine) as db:
        row = db.get(models.ProductionSchedule, UUID(scheduled.json()["id"]))
        row.next_due_at = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    run_worker("--profile", "production")
    dispatch = client.get(schedule_path, params=scope).json()["dispatches"][0]
    assert dispatch["automatic"] is True
    assert dispatch["status"] == "succeeded", dispatch["detail"]
    assert dispatch["deployment_id"] == deployment["id"]
    scheduled_run = dispatch["pipeline_run_id"]
    assert scheduled_run != production_run["id"]
    assert client.get(production).json()["latest_published_run_id"] == scheduled_run
    assert client.get(f"/api/pipeline/runs/{scheduled_run}/output").json() == output
    flow = f"/api/features/{feature_id}/pipeline/runs/{scheduled_run}/flow"
    stages = {stage["stage"]: stage for stage in client.get(flow).json()["stages"]}
    assert stages["mapping"]["status"] == "complete"
    assert stages["mapping"]["sha256"] == sha256(b"customer_id,country\r\nC-007,mx\r\n")
    assert stages["quality"]["status"] == "warning"
    assert client.get(flow + "/mapping/preview").json()["rows"] == [["C-007", "mx"]]
    assert client.get(flow + "/publication/preview").json() == output
    sql_preview = client.post(
        f"/api/features/{feature_id}/query-runs",
        json={
            "snapshot": {"kind": "curated", "id": scheduled_run},
            "sql": "SELECT country, count(*) AS n FROM snapshot GROUP BY country",
        },
    )
    assert sql_preview.status_code == 201, sql_preview.text
    assert sql_preview.json()["rows"] == [["MX", 1]]
    path = f"/features/{feature_id}"
    saved_count = create(
        client,
        path + "/queries",
        {
            "name": "Mapped output count",
            "sql": "SELECT count(*) FROM snapshot WHERE country = 'MX'",
        },
    )
    check = create(
        client,
        path + "/sql-checks",
        {
            "name": "One mapped customer",
            "query_id": saved_count["id"],
            "query_revision": saved_count["revision"],
            "expected_count": 1,
            "requirement_ids": [technical_requirement],
        },
    )
    evidence = create(
        client,
        f"{path}/sql-checks/{check['id']}/runs",
        {"snapshot": {"kind": "curated", "id": scheduled_run}},
    )
    assert evidence["outcome"] == "passed"
    assert evidence["observed_count"] == 1


def run_worker(*args):
    result = subprocess.run(
        [sys.executable, "-m", "etl_workbench.worker", "--once", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def execution_requests(client, feature_id, kind):
    response = client.get(f"/api/features/{feature_id}/execution-requests", params={"kind": kind})
    assert response.status_code == 200, response.text
    return response.json()


def test_execution_queue_enforces_gates_and_links_results(
    client, repository, requirement, monkeypatch
):
    feature, _, _ = requirement
    repo, sha = repository
    release = create_candidate(client, feature, sha)
    verify_path = f"/api/releases/{release['id']}/verification-requests"
    batch_path = f"/api/features/{feature}/pipeline/requests"
    batch = upload_csv(client, feature, "customer_id,country\nC-007,ca\n")
    payload = {"release_id": release["id"], "batch_id": batch["id"]}
    assert client.post(verify_path, headers=client.approver_headers).status_code == 403
    assert client.post(verify_path).status_code == 422
    approve(client, release)
    assert client.post(batch_path, json=payload).status_code == 422

    response = client.post(verify_path)
    assert response.status_code == 202
    cancelled = response.json()
    cancel = f"/api/execution-requests/{cancelled['id']}/cancel"
    assert client.post(cancel, headers=client.approver_headers).status_code == 403
    assert client.post(cancel).json()["state"] == "cancelled"
    response = client.post(verify_path)
    assert response.status_code == 202
    waiting = response.json()
    assert waiting["id"] != cancelled["id"]
    assert waiting["requested_by"] == "test-author"
    duplicate = client.post(verify_path)
    assert duplicate.status_code == 200
    assert duplicate.json() == waiting

    def verify_fixture(*_):
        assert execution_requests(client, feature, "verification")[0]["state"] == "running"
        assert client.post(f"/api/execution-requests/{waiting['id']}/cancel").status_code == 409
        manifest = release["manifest"]
        return RowFingerprint(manifest["expected_rows"], manifest["expected_rows_sha256"])

    monkeypatch.setattr(verify_release, "container_result", verify_fixture)
    with Session(client.app.state.engine) as db:
        finished = execution_queue.process_next(db, GitSource(repo))
        assert finished.state == models.ExecutionState.SUCCEEDED
        assert str(finished.id) == waiting["id"]
        check_id = str(finished.release_check_id)

    other = create(client, "/features", {"title": "Other"})
    other_batch = upload_csv(client, other["id"], "customer_id,country\nC-008,in\n")
    assert (
        client.post(batch_path, json={**payload, "batch_id": other_batch["id"]}).status_code == 422
    )
    assert not execution_requests(client, other["id"], "verification")
    assert client.post(batch_path, headers=client.approver_headers, json=payload).status_code == 403
    response = client.post(batch_path, json=payload)
    assert response.status_code == 202
    monkeypatch.setattr(
        verify_release, "container_rows", lambda *_: [{"customer_id": "C-007", "country": "CA"}]
    )
    with Session(client.app.state.engine) as db:
        finished = execution_queue.process_next(db, GitSource(repo))
        assert finished.state == models.ExecutionState.SUCCEEDED
        assert str(finished.id) == response.json()["id"]
        run_id = finished.pipeline_run_id
    state = client.get(f"/api/features/{feature}/pipeline").json()
    assert state["latest_published_run_id"] == run_id
    assert state["runs"][0]["verification_id"] == check_id
    assert execution_requests(client, feature, "batch")[0]["pipeline_run_id"] == run_id


def test_execution_queue_discards_results_after_deadline(
    client, repository, requirement, monkeypatch
):
    feature, _, _ = requirement
    repo, sha = repository
    release = approve(client, create_candidate(client, feature, sha))
    path = f"/api/releases/{release['id']}/verification-requests"
    assert client.post(path).status_code == 202
    clock = datetime.now(UTC)
    manifest = release["manifest"]
    fixture = RowFingerprint(manifest["expected_rows"], manifest["expected_rows_sha256"])

    class WorkerClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    def advance_clock():
        nonlocal clock
        clock += pipeline.RUN_WINDOW + timedelta(seconds=1)

    def late_fixture(*_):
        advance_clock()
        return fixture

    monkeypatch.setattr(execution_queue, "datetime", WorkerClock)
    monkeypatch.setattr(verify_release, "container_result", late_fixture)
    with Session(client.app.state.engine) as db:
        interrupted = execution_queue.process_next(db, GitSource(repo))
        assert interrupted.state == models.ExecutionState.INTERRUPTED
        assert interrupted.release_check_id is None
    assert client.get(f"/api/features/{feature}/releases").json()[0]["checks"] == []
    assert client.post(path).status_code == 202
    monkeypatch.setattr(verify_release, "container_result", lambda *_: fixture)
    with Session(client.app.state.engine) as db:
        assert (
            execution_queue.process_next(db, GitSource(repo)).state
            == models.ExecutionState.SUCCEEDED
        )

    batch = upload_csv(client, feature, "customer_id,country\nC-007,ca\n")
    queued = client.post(
        f"/api/features/{feature}/pipeline/requests",
        json={"release_id": release["id"], "batch_id": batch["id"]},
    )
    assert queued.status_code == 202, queued.text

    def late_batch(*_):
        advance_clock()
        return [{"customer_id": "C-007", "country": "CA"}]

    monkeypatch.setattr(verify_release, "container_rows", late_batch)
    with Session(client.app.state.engine) as db:
        interrupted = execution_queue.process_next(db, GitSource(repo))
        assert interrupted.state == models.ExecutionState.INTERRUPTED
        assert db.get(models.PipelineRun, interrupted.pipeline_run_id).output is None
    assert client.get(f"/api/features/{feature}/pipeline").json()["latest_published_run_id"] is None


def upload_csv(client: TestClient, feature_id: str, csv: str) -> dict:
    response = client.post(
        f"/api/features/{feature_id}/pipeline/batches",
        params={"filename": "source.csv"},
        headers={"Content-Type": "text/csv"},
        content=csv.encode(),
    )
    assert response.status_code == 201, response.text
    return response.json()


def run_batch(client: TestClient, release_id: str, batch_id: str, repo: Path) -> models.PipelineRun:
    with Session(client.app.state.engine, expire_on_commit=False) as db:
        return pipeline.run_batch(
            db,
            db.get(models.Release, UUID(release_id)),
            db.get(models.RawBatch, UUID(batch_id)),
            GitSource(repo),
        )


def test_batch_landing_is_feature_scoped_validated_and_preserves_raw_data(
    client: TestClient,
    requirement: tuple[str, str, str],
):
    feature, _, _ = requirement
    path = f"/api/features/{feature}/pipeline/batches"
    content = b'key,note\r\n C-01 ,"hello, world"\r\n'
    batch = upload_csv(client, feature, content.decode())
    duplicate = client.post(
        path,
        params={"filename": "renamed.csv"},
        headers={"Content-Type": "text/csv"},
        content=content,
    )
    assert duplicate.status_code == 200
    assert duplicate.json() == batch
    assert batch["filename"] == "source.csv"
    assert batch["row_count"] == 1
    raw = client.get(f"/api/pipeline/batches/{batch['id']}/preview")
    assert raw.json()["rows"] == [[" C-01 ", "hello, world"]]

    def upload_invalid(content: bytes, status: int) -> None:
        response = client.post(
            path,
            params={"filename": "invalid.csv"},
            headers={"Content-Type": "text/csv"},
            content=content,
        )
        assert response.status_code == status, response.text

    upload_invalid(b"key,key\n1,2\n", 422)
    upload_invalid(b'key,note\n1,"unterminated\n', 422)
    upload_invalid(b"key,note\n1\n", 422)
    upload_invalid(b"key\n" + b"x" * MAX_CSV_BYTES, 413)
    assert client.get(f"/api/features/{feature}/pipeline").json()["batches"] == [batch]
    other = create(client, "/features", {"title": "Other feature"})
    assert upload_csv(client, other["id"], content.decode())["id"] != batch["id"]


def test_pipeline_keeps_last_publication_after_failure_and_out_of_order_completion(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    feature_id, _, _ = requirement
    repo, sha = repository
    candidate = create_candidate(client, feature_id, sha)
    release = approve(client, candidate)
    release_id = release["id"]
    endpoint = f"/api/features/{feature_id}/pipeline"
    batch = upload_csv(client, feature_id, "customer_id,country\n C-001 ,gb\n")
    newer_batch = upload_csv(client, feature_id, "customer_id,country\n C-002 ,in\n")

    assert client.get(endpoint).json()["eligible_releases"] == []
    with pytest.raises(verify_release.VerificationError, match="passing fixture"):
        run_batch(client, release_id, batch["id"], repo)

    manifest = release["manifest"]
    monkeypatch.setattr(
        verify_release,
        "container_result",
        lambda *_: RowFingerprint(manifest["expected_rows"], manifest["expected_rows_sha256"]),
    )
    with Session(client.app.state.engine) as db:
        check = verify_release.verify(db, db.get(models.Release, UUID(release_id)), GitSource(repo))
        check_id = str(check.id)
    assert client.get(endpoint).json()["eligible_releases"] == [
        {"id": release_id, "version": "0.2.0"}
    ]

    def successful_output(directory, _image, *_):
        assert (directory / "source.csv").read_bytes().startswith(b"customer_id,country")
        return [{"customer_id": "C-002", "country": "IN"}]

    def finish_newer_first(_directory, _image, *_):
        assert client.get(endpoint).json()["runs"][0]["status"] == "running"
        monkeypatch.setattr(verify_release, "container_rows", successful_output)
        assert run_batch(client, release_id, newer_batch["id"], repo).status == "succeeded"
        return [{"customer_id": "C-001", "country": "GB"}]

    monkeypatch.setattr(verify_release, "container_rows", finish_newer_first)
    older_run = run_batch(client, release_id, batch["id"], repo)
    assert older_run.status == "succeeded"

    def fail(_directory, _image, *_):
        raise verify_release.VerificationError("The example batch failed.")

    monkeypatch.setattr(verify_release, "container_rows", fail)
    failed = run_batch(client, release_id, batch["id"], repo)
    assert failed.status == "failed"
    state = client.get(endpoint).json()
    assert [row["status"] for row in state["runs"]] == ["failed", "succeeded", "succeeded"]
    assert all(row["verification_id"] == check_id for row in state["runs"])
    assert state["latest_published_run_id"] == state["runs"][1]["id"]
    latest = client.get(f"/api/pipeline/runs/{state['latest_published_run_id']}/output")
    assert latest.json()["rows"] == [["C-002", "IN"]]
    assert client.get(f"/api/pipeline/runs/{older_run.id}/output").json()["rows"] == [
        ["C-001", "GB"]
    ]
    assert client.get(f"/api/pipeline/runs/{failed.id}/output").status_code == 409


def create_reference_version(
    client: TestClient, feature_id: str, version: str, target: str
) -> dict:
    return create(
        client,
        f"/features/{feature_id}/references",
        {
            "name": "Country aliases",
            "version": version,
            "entries": [{"source": "ca", "target": target}],
        },
    )


def create_country_mapping(
    client: TestClient,
    feature_id: str,
    version: str,
    reference_id: str,
    policy: str = "keep",
) -> dict:
    return create(
        client,
        f"/features/{feature_id}/mappings",
        {
            "name": "Customer fields",
            "version": version,
            "fields": [
                {"source": "customer_id", "target": "customer_id", "operation": "trim"},
                {
                    "source": "country",
                    "target": "country",
                    "operation": "lookup",
                    "reference_id": reference_id,
                    "on_unmapped": policy,
                },
            ],
        },
    )


def test_mapping_and_lookup_versions_are_pinned_through_preview_and_execution(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    feature, _, _ = requirement
    repo, sha = repository
    reference = create_reference_version(client, feature, "v1", "mx")
    mapping = create_country_mapping(client, feature, "v1", reference["id"])
    candidate = create_candidate(client, feature, sha, mapping_id=mapping["id"])
    release = approve(client, candidate)
    assert release["manifest"]["mapping"] == mapping
    assert sha256(canonical_json(release["manifest"])) == release["manifest_sha256"]

    newer_reference = create_reference_version(client, feature, "v2", "us")
    newer_mapping = create_country_mapping(client, feature, "v2", newer_reference["id"])
    batch = upload_csv(client, feature, "customer_id,country\n C-008 ,ca\n")
    for selected, code in [(mapping, "mx"), (newer_mapping, "us")]:
        result = client.get(
            f"/api/mappings/{selected['id']}/preview", params={"batch_id": batch["id"]}
        )
        assert result.status_code == 200, result.text
        assert result.json()["rows"] == [["C-008", code]]
    raw = client.get(f"/api/pipeline/batches/{batch['id']}/preview")
    assert raw.json()["rows"] == [[" C-008 ", "ca"]]

    def fixture_result(directory, _image):
        _, rows = parse_csv((directory / "source.csv").read_bytes())
        assert rows == [["C-002", "gb"], ["C-001", "in"], ["", "us"]]
        manifest = release["manifest"]
        return RowFingerprint(manifest["expected_rows"], manifest["expected_rows_sha256"])

    monkeypatch.setattr(verify_release, "container_result", fixture_result)
    with Session(client.app.state.engine) as db:
        row = db.get(models.Release, UUID(release["id"]))
        result = verify_release.verify(db, row, GitSource(repo))
        assert result.outcome.value == "passed", result.detail

    def batch_result(directory, _image, *_):
        _, rows = parse_csv((directory / "source.csv").read_bytes())
        assert rows == [["C-008", "mx"]]
        return [{"customer_id": "C-008", "country": "MX"}]

    monkeypatch.setattr(verify_release, "container_rows", batch_result)
    run = run_batch(client, release["id"], batch["id"], repo)
    assert run.status.value == "succeeded", run.detail


def test_mapping_errors_are_reported_and_versions_stay_feature_scoped(
    client: TestClient,
    requirement: tuple[str, str, str],
):
    feature, _, _ = requirement
    reference = create_reference_version(client, feature, "v1", "mx")
    mapping = create_country_mapping(client, feature, "v1", reference["id"], policy="error")
    other = create(client, "/features", {"title": "Different feature"})["id"]
    duplicate = client.post(
        f"/api/features/{feature}/references",
        json={"name": reference["name"], "version": "v1", "entries": reference["entries"]},
    )
    assert duplicate.status_code == 409
    foreign = client.post(
        f"/api/features/{other}/mappings",
        json={"name": "Customer fields", "version": "v1", "fields": mapping["fields"]},
    )
    assert foreign.status_code == 422
    batch = upload_csv(client, feature, "customer_id,country\n C-008 ,gb\n")
    rejected = client.get(
        f"/api/mappings/{mapping['id']}/preview", params={"batch_id": batch["id"]}
    )
    assert rejected.status_code == 422
    assert "No lookup match for 'country' in data row 1" in rejected.json()["detail"]
    other_batch = upload_csv(client, other, "customer_id,country\n C-008 ,ca\n")
    wrong = client.get(
        f"/api/mappings/{mapping['id']}/preview", params={"batch_id": other_batch["id"]}
    )
    assert wrong.status_code == 404


def save_schedule(client: TestClient, feature_id: str, release_id: str, **settings) -> dict:
    response = client.put(
        f"/api/features/{feature_id}/schedule",
        json={"release_id": release_id, "interval_minutes": 60, **settings},
    )
    assert response.status_code == 200, response.text
    return response.json()


def verified_candidate(client, feature_id, repo, sha, monkeypatch):
    release = approve(client, create_candidate(client, feature_id, sha))
    manifest = release["manifest"]
    monkeypatch.setattr(
        verify_release,
        "container_result",
        lambda *_: RowFingerprint(manifest["expected_rows"], manifest["expected_rows_sha256"]),
    )
    with Session(client.app.state.engine) as db:
        row = db.get(models.Release, UUID(release["id"]))
        result = verify_release.verify(db, row, GitSource(repo))
        assert result.outcome == "passed"
    return release


def test_scheduler_waits_for_fresh_publication_and_records_upstream_run(
    client: TestClient,
    repository: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
):
    repo, sha = repository
    upstream = create(client, "/features", {"title": "Upstream feed"})["id"]
    downstream = create(client, "/features", {"title": "Downstream feed"})["id"]
    release_up = verified_candidate(client, upstream, repo, sha, monkeypatch)
    release_down = verified_candidate(client, downstream, repo, sha, monkeypatch)
    upload_csv(client, upstream, "customer_id,country\n C-002 ,in\n")
    upload_csv(client, downstream, "customer_id,country\n C-001 ,ca\n")
    save_schedule(client, upstream, release_up["id"], priority=1)
    down = save_schedule(
        client,
        downstream,
        release_down["id"],
        priority=100,
        upstream_feature_ids=[upstream],
        freshness_minutes=5,
    )
    cycle = client.put(
        f"/api/features/{upstream}/schedule",
        json={
            "release_id": release_up["id"],
            "interval_minutes": 60,
            "upstream_feature_ids": [downstream],
        },
    )
    assert cycle.status_code == 422
    assert "cycle" in cycle.json()["detail"]

    engine = client.app.state.engine
    now = datetime.now(UTC)
    with Session(engine) as db:
        for schedule in db.query(models.PipelineSchedule):
            schedule.next_due_at = now - timedelta(hours=3)
        db.commit()

    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [{"ok": True}])
    with Session(engine) as db:
        upstream_run = scheduler.dispatch_next(db, GitSource(repo), now)
    assert upstream_run is not None
    up = client.get(f"/api/features/{upstream}/schedule").json()
    assert up["dispatches"][0]["pipeline_run_id"] == upstream_run
    assert up["dispatches"][0]["automatic"] is True
    assert datetime.fromisoformat(up["schedule"]["next_due_at"]) > now
    status = client.get(f"/api/features/{downstream}/schedule").json()
    assert status["schedule"]["id"] == down["id"]
    assert status["dispatches"][0]["status"] == "queued"
    assert "Upstream feed" in status["dispatches"][0]["detail"]

    with Session(engine) as db:
        published = db.get(models.PipelineRun, upstream_run)
        completion = published.finished_at.replace(tzinfo=UTC)
        published.finished_at = now - timedelta(minutes=10)
        db.commit()
        assert scheduler.dispatch_next(db, GitSource(repo), now) is None
        published.finished_at = completion
        db.commit()
        downstream_run = scheduler.dispatch_next(db, GitSource(repo), now + timedelta(seconds=2))
        assert downstream_run is not None
        assert scheduler.dispatch_next(db, GitSource(repo), now + timedelta(seconds=2)) is None

    status = client.get(f"/api/features/{downstream}/schedule").json()
    request = status["dispatches"][0]
    assert len(status["dispatches"]) == 1
    assert request["status"] == "succeeded"
    assert request["pipeline_run_id"] == downstream_run
    assert request["upstream_runs"] == [{"feature_id": upstream, "run_id": upstream_run}]


def test_schedule_priority_pause_and_cancel_apply_to_queued_work(
    client: TestClient,
    repository: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
):
    repo, sha = repository
    low = create(client, "/features", {"title": "Lower priority"})["id"]
    high = create(client, "/features", {"title": "Higher priority"})["id"]
    low_release = verified_candidate(client, low, repo, sha, monkeypatch)
    high_release = verified_candidate(client, high, repo, sha, monkeypatch)
    save_schedule(client, low, low_release["id"], priority=1)
    save_schedule(client, high, high_release["id"], priority=90)
    upload_csv(client, low, "key\nlow\n")
    upload_csv(client, high, "key\nhigh\n")
    low_path = f"/features/{low}/schedule"
    high_path = f"/features/{high}/schedule"
    first = create(client, low_path + "/queue", {})
    second = create(client, high_path + "/queue", {})
    assert client.post("/api" + high_path + "/queue").status_code == 409

    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [{"ok": True}])
    with Session(client.app.state.engine) as db:
        assert scheduler.dispatch_next(db, GitSource(repo)) is not None
    status = client.get("/api" + high_path).json()["dispatches"][0]
    assert status["id"] == second["id"]
    assert status["status"] == "succeeded"
    assert client.get("/api" + low_path).json()["dispatches"][0]["status"] == "queued"

    cancelled = client.post(f"/api/schedule-dispatches/{first['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    paused = client.patch("/api" + low_path + "/state", json={"enabled": False}).json()
    assert paused["next_due_at"] is None
    assert create(client, low_path + "/queue", {})["automatic"] is False
    resumed = client.patch("/api" + low_path + "/state", json={"enabled": True}).json()
    assert resumed["next_due_at"]


def create_quality_policy(client: TestClient, feature_id: str, rules: list[dict], version="v1"):
    return create(
        client,
        f"/features/{feature_id}/quality/policies",
        {"name": "Customer quality", "version": version, "rules": rules},
    )


def approved_quality_release(client, feature_id, repo, sha, policy, monkeypatch, **kwargs):
    release = approve(
        client,
        create_candidate(client, feature_id, sha, quality_policy_id=policy["id"], **kwargs),
    )
    expected = [json.loads(line) for line in (repo / EXPECTED).read_text().splitlines()]
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: expected)
    with Session(client.app.state.engine) as db:
        check = verify_release.verify(
            db, db.get(models.Release, UUID(release["id"])), GitSource(repo)
        )
        return release, check.outcome


def test_quality_blocks_publication_and_retains_candidate_evidence(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    feature, req_id, _ = requirement
    repo, sha = repository
    policy = create_quality_policy(
        client,
        feature,
        [
            {
                "key": "customer-id",
                "title": "Customer identifier",
                "kind": "required",
                "column": "customer_id",
                "requirement_id": req_id,
            },
            {
                "key": "country",
                "title": "Expected country",
                "kind": "allowed_values",
                "column": "country",
                "severity": "warning",
                "allowed_values": ["GB", "IN"],
            },
        ],
    )
    release, passed = approved_quality_release(client, feature, repo, sha, policy, monkeypatch)
    assert passed == "passed"
    assert release["manifest"]["quality_policy"] == policy
    assert sha256(canonical_json(release["manifest"])) == release["manifest_sha256"]
    create_quality_policy(
        client,
        feature,
        [
            {"key": "new-rule", "title": "Three rows", "kind": "min_rows", "minimum": 3},
        ],
        version="v2",
    )
    batch = upload_csv(client, feature, "customer_id,country\nC-001,gb\n")

    monkeypatch.setattr(
        verify_release,
        "container_rows",
        lambda *_: [{"customer_id": "C-001", "country": "ZZ"}],
    )
    published = run_batch(client, release["id"], batch["id"], repo)
    assert published.status == "succeeded"

    monkeypatch.setattr(
        verify_release,
        "container_rows",
        lambda *_: [{"customer_id": " ", "country": "GB"}],
    )
    blocked = run_batch(client, release["id"], batch["id"], repo)
    assert blocked.status == "failed"
    assert "Publication blocked" in blocked.detail

    base = f"/api/features/{feature}"
    pipeline_state = client.get(base + "/pipeline").json()
    assert pipeline_state["latest_published_run_id"] == published.id
    assert client.get(f"/api/pipeline/runs/{blocked.id}/output").status_code == 409
    results = client.get(base + "/quality/results").json()
    assert len(results) == 4
    finding = next(
        item for item in results if item["pipeline_run_id"] == blocked.id and item["violations"]
    )
    assert finding["severity"] == "blocking"
    assert finding["policy_version"] == "v1"
    assert finding["raw_batch_id"] == batch["id"]
    assert finding["output_sha256"] == blocked.output_sha256
    assert finding["requirement_id"] == req_id
    assert finding["finding_state"] == "open"
    assert finding["sample_rows"] == [1]
    path = f"/api/quality/results/{finding['id']}"
    evidence = client.get(path + "/evidence").json()
    assert evidence["rows"] == [[" ", "GB"]]
    assert (
        client.patch(
            path + "/triage",
            json={
                "finding_state": "resolved",
                "revision": 0,
            },
        ).status_code
        == 422
    )
    update = {
        "finding_state": "resolved",
        "revision": 0,
        "assignee": "Data team",
        "note": "Fixed source.",
    }
    result = client.patch(path + "/triage", json=update)
    assert result.status_code == 200, result.text
    assert result.json()["revision"] == 1
    assert result.json()["finding_state"] == "resolved"
    assert client.patch(path + "/triage", json=update).status_code == 409


def test_blocking_fixture_rule_makes_release_ineligible(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    feature, _, _ = requirement
    repo, sha = repository
    policy = create_quality_policy(
        client,
        feature,
        [
            {"key": "row-count", "title": "Three rows", "kind": "min_rows", "minimum": 3},
        ],
    )
    _, outcome = approved_quality_release(client, feature, repo, sha, policy, monkeypatch)
    assert outcome == "failed"
    assert client.get(f"/api/features/{feature}/pipeline").json()["eligible_releases"] == []
