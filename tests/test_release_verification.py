import os
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from etl_workbench import models, verify_release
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
