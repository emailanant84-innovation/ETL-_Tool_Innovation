import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from sqlalchemy.orm import Session
from test_release_verification import JOB, approve, create, create_candidate, git
from test_release_verification import repository as repository
from test_release_verification import requirement as requirement

from etl_workbench import models, verify_release
from etl_workbench.git_source import GitSource, GitUnavailable
from etl_workbench.release_contract import RowFingerprint
from etl_workbench.review_git import ReviewGit


@pytest.fixture
def delivery_remote(repository, tmp_path, monkeypatch):
    repo, base = repository
    remote = tmp_path / "review.git"
    git(repo, "init", "--bare", "--initial-branch=integration", str(remote))
    git(repo, "remote", "add", "review-host", str(remote))
    git(repo, "push", "review-host", f"{base}:refs/heads/integration")
    monkeypatch.setenv("ETL_GIT_REVIEW_REMOTE", "review-host")
    monkeypatch.setenv("ETL_GIT_REVIEW_TARGET", "integration")
    monkeypatch.setenv("ETL_GIT_REVIEW_WEB_URL", "https://example.invalid/etl/jobs")
    return remote


def draft_release(client, feature_id, base):
    draft = create(
        client,
        f"/features/{feature_id}/code-drafts",
        {
            "title": "Review Spark changes",
            "job_path": JOB,
            "base_commit": base,
        },
    )
    saved = create(
        client,
        f"/code-drafts/{draft['id']}/commits",
        {
            "expected_head": base,
            "source": "# Review changes\n" + draft["source"],
            "message": "Record review candidate",
        },
    )
    return create_candidate(client, feature_id, saved["head"])


def verify_fixture(client, release, repo, monkeypatch):
    manifest = release["manifest"]
    fixture = RowFingerprint(manifest["expected_rows"], manifest["expected_rows_sha256"])
    monkeypatch.setattr(verify_release, "container_result", lambda *_: fixture)
    with Session(client.app.state.engine) as db:
        check = verify_release.verify(
            db, db.get(models.Release, UUID(release["id"])), GitSource(repo)
        )
        assert check.outcome is models.VerificationOutcome.PASSED
        return str(check.id)


def test_promotion_requires_exact_reviewed_and_verified_commit(
    client, repository, requirement, delivery_remote, tmp_path, monkeypatch
):
    repo, base = repository
    feature, _, _ = requirement
    release = draft_release(client, feature, base)
    commit = release["manifest"]["commit_sha"]
    path = f"/api/releases/{release['id']}/delivery"
    response = client.get(path)
    assert response.json() == {
        "configured": True,
        "target_branch": "integration",
        "review": None,
        "promotion": None,
    }

    assert client.post(path + "/review", headers=client.approver_headers).status_code == 403
    assert client.post(path + "/promote", headers=client.approver_headers).status_code == 403
    published = client.post(path + "/review")
    assert published.status_code == 200, published.text
    review = published.json()["review"]
    assert review["publisher"] == "test-author"
    assert "compare/integration...workbench%2Freview%2F" in review["compare_url"]
    assert git(delivery_remote, "rev-parse", "refs/heads/" + review["branch"]) == commit
    assert git(delivery_remote, "rev-parse", "refs/heads/integration") == base
    assert client.post(path + "/review").json()["review"] == review
    assert client.post(path + "/promote").status_code == 422
    approval = approve(client, release)
    assert client.post(path + "/promote").status_code == 422
    verification = verify_fixture(client, approval, repo, monkeypatch)
    assert client.post(path + "/promote").status_code == 409
    assert git(delivery_remote, "tag", "-l") == ""

    remote_checkout = tmp_path / "reviewer"
    git(repo, "clone", str(delivery_remote), str(remote_checkout))
    head = "origin/" + review["branch"]
    git(remote_checkout, "merge", "--squash", head)
    git(remote_checkout, "commit", "-qm", "Squashed review")
    git(remote_checkout, "push", "origin", "integration")
    assert client.post(path + "/promote").status_code == 409
    assert git(delivery_remote, "tag", "-l") == ""

    git(remote_checkout, "merge", "--no-ff", "--no-edit", head)
    reviewed_tip = git(remote_checkout, "rev-parse", "HEAD")
    git(remote_checkout, "push", "origin", "integration")
    # Review hosts can remove the feature branch after merge.
    git(delivery_remote, "update-ref", "-d", "refs/heads/" + review["branch"])
    monkeypatch.setenv("ETL_GIT_REVIEW_TARGET", "another-target")
    assert client.post(path + "/promote").status_code == 409
    monkeypatch.setenv("ETL_GIT_REVIEW_TARGET", "integration")

    publish = ReviewGit.publish

    def finish_then_lose_response(self, ref, oid):
        publish(self, ref, oid)
        if ref.startswith("refs/tags/"):
            raise GitUnavailable("Simulated lost response.")

    monkeypatch.setattr(ReviewGit, "publish", finish_then_lose_response)
    assert client.post(path + "/promote").status_code == 503
    pending = client.get(path).json()["promotion"]
    assert pending["promoted_at"] is None and pending["tag_sha"] is None
    remote_oid = git(delivery_remote, "rev-parse", "refs/tags/" + pending["tag"])

    monkeypatch.setattr(ReviewGit, "publish", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.post(path + "/promote"), range(2)))
    assert all(result.status_code == 200 for result in results), [result.text for result in results]
    promoted = results[0].json()["promotion"]
    assert results[1].json()["promotion"] == promoted
    assert promoted["promoter"] == "test-author"
    assert promoted["promoted_at"]
    assert promoted["requested_at"] == pending["requested_at"]
    assert promoted["tag_sha"] == remote_oid
    assert promoted["verification_id"] == verification
    assert promoted["review_tip_sha"] == reviewed_tip
    assert git(delivery_remote, "rev-parse", "refs/heads/integration") == reviewed_tip
    tag_type = git(delivery_remote, "cat-file", "-t", remote_oid)
    assert tag_type == "tag"
    assert git(delivery_remote, "rev-parse", "refs/tags/" + promoted["tag"] + "^{}") == commit
    metadata = json.loads(git(delivery_remote, "cat-file", "tag", remote_oid).split("\n\n", 1)[1])
    assert metadata["manifest_sha256"] == release["manifest_sha256"]
    assert metadata["verification_id"] == verification
    assert metadata["review_tip_sha"] == reviewed_tip
    assert client.post(path + "/promote").json()["promotion"] == promoted


def test_review_and_production_refs_are_never_replaced(
    client, repository, requirement, delivery_remote, monkeypatch
):
    repo, base = repository
    feature, _, _ = requirement
    pending = draft_release(client, feature, base)
    path = f"/api/releases/{pending['id']}/delivery"
    review_ref = f"refs/heads/workbench/review/{pending['id']}"
    git(delivery_remote, "update-ref", review_ref, base)
    assert client.post(path + "/review").status_code == 409
    assert client.get(path).json()["review"]["published_at"] is None
    assert git(delivery_remote, "rev-parse", review_ref) == base
    git(delivery_remote, "update-ref", "-d", review_ref)
    assert client.post(path + "/review").status_code == 200

    release = approve(client, pending)
    verify_fixture(client, release, repo, monkeypatch)
    commit = release["manifest"]["commit_sha"]
    git(repo, "push", "review-host", f"{commit}:refs/heads/integration")
    tag_ref = f"refs/tags/workbench/production/{release['id']}"
    git(delivery_remote, "update-ref", tag_ref, base)
    assert client.post(path + "/promote").status_code == 409
    assert git(delivery_remote, "rev-parse", tag_ref) == base
    assert client.get(path).json()["promotion"]["promoted_at"] is None


def test_review_remote_requires_configuration(client, repository, requirement, monkeypatch):
    _, base = repository
    feature, _, _ = requirement
    release = create_candidate(client, feature, base)
    monkeypatch.delenv("ETL_GIT_REVIEW_REMOTE", raising=False)
    path = f"/api/releases/{release['id']}/delivery"
    assert client.get(path).json()["configured"] is False
    assert client.post(path + "/review").status_code == 503
    assert client.get(path).json()["review"] is None
