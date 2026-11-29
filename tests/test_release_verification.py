import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from etl_workbench import models, pipeline, verify_release
from etl_workbench.git_source import GitSource
from etl_workbench.release_contract import RowFingerprint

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


def approve(client: TestClient, release: dict) -> dict:
    response = client.post(
        f"/api/releases/{release['id']}/approve",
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
    assert (
        client.post(
            f"/api/releases/{release_id}/approve",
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


@pytest.mark.skipif(
    not IMAGE_ID, reason="Set ETL_TEST_SPARK_IMAGE_ID to run the Docker integration."
)
def test_approved_pyspark_release_matches_csv_fixture(
    client: TestClient,
    repository: tuple[Path, str],
    requirement: tuple[str, str, str],
):
    feature_id, _, _ = requirement
    repo, sha = repository
    candidate = create_candidate(client, feature_id, sha)
    approval = approve(client, candidate)
    with Session(client.app.state.engine) as db:
        release = db.get(models.Release, UUID(approval["id"]))
        check = verify_release.verify(db, release, GitSource(repo))
        assert check.outcome == models.VerificationOutcome.PASSED, check.detail
        assert check.actual_rows == 2

        check_id = str(check.id)

    batch = upload_csv(client, feature_id, "customer_id,country\n C-007 ,ca\n,us\n")
    result = subprocess.run(
        [sys.executable, "-m", "etl_workbench.pipeline", approval["id"], batch["id"]],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    state = client.get(f"/api/features/{feature_id}/pipeline").json()
    run = state["runs"][0]
    assert run["verification_id"] == check_id
    assert run["output_rows"] == 1
    assert state["latest_published_run_id"] == run["id"]
    output = client.get(f"/api/pipeline/runs/{run['id']}/output").json()
    assert dict(zip(output["columns"], output["rows"][0], strict=True)) == {
        "customer_id": "C-007",
        "country": "CA",
    }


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
    upload_invalid(b"key\n" + b"x" * pipeline.MAX_CSV_BYTES, 413)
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

    def successful_output(directory, _image):
        assert (directory / "source.csv").read_bytes().startswith(b"customer_id,country")
        return [{"customer_id": "C-002", "country": "IN"}]

    def finish_newer_first(_directory, _image):
        assert client.get(endpoint).json()["runs"][0]["status"] == "running"
        monkeypatch.setattr(verify_release, "container_rows", successful_output)
        assert run_batch(client, release_id, newer_batch["id"], repo).status == "succeeded"
        return [{"customer_id": "C-001", "country": "GB"}]

    monkeypatch.setattr(verify_release, "container_rows", finish_newer_first)
    older_run = run_batch(client, release_id, batch["id"], repo)
    assert older_run.status == "succeeded"

    def fail(_directory, _image):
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
