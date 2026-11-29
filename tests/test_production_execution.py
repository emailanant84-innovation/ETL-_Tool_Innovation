from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session
from test_release_delivery import delivery_remote as delivery_remote
from test_release_delivery import draft_release, verify_fixture
from test_release_verification import approve, create, create_candidate, git, upload_csv
from test_release_verification import repository as repository
from test_release_verification import requirement as requirement

from etl_workbench import execution_queue, models, scheduler, verify_release
from etl_workbench.git_source import GitSource


def promote(client, release, repo, monkeypatch):
    approve(client, release)
    check_id = verify_fixture(client, release, repo, monkeypatch)
    path = f"/api/releases/{release['id']}/delivery"
    published = client.post(path + "/review")
    assert published.status_code == 200, published.text
    head = release["manifest"]["commit_sha"]
    git(repo, "push", "review-host", f"{head}:refs/heads/integration")
    promoted = client.post(path + "/promote")
    assert promoted.status_code == 200, promoted.text
    return promoted.json()["promotion"], check_id


def test_production_deployment_preserves_tag_and_fixture_check_and_isolates_runs(
    client, repository, requirement, delivery_remote, monkeypatch
):
    repo, base = repository
    feature, _, _ = requirement
    release = draft_release(client, feature, base)
    endpoint = f"/api/features/{feature}/production"
    payload = {"release_id": release["id"]}

    assert client.get(endpoint).json()["promoted_releases"] == []
    assert client.post(endpoint + "/deployments", json=payload).status_code == 422
    promotion, promoted_check = promote(client, release, repo, monkeypatch)
    assert (
        client.post(
            endpoint + "/deployments", json=payload, headers=client.approver_headers
        ).status_code
        == 403
    )
    ref = "refs/tags/" + promotion["tag"]
    git(delivery_remote, "update-ref", ref, base)
    assert client.post(endpoint + "/deployments", json=payload).status_code == 409
    assert client.get(endpoint).json()["deployments"] == []
    git(delivery_remote, "update-ref", ref, promotion["tag_sha"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(lambda _: client.post(endpoint + "/deployments", json=payload), range(2))
        )
    assert sorted(response.status_code for response in responses) == [200, 201]
    deployment = responses[0].json()
    assert responses[1].json() == deployment
    assert deployment["verification_id"] == promoted_check
    assert deployment["tag_sha"] == promotion["tag_sha"]
    assert deployment["manifest_sha256"] == release["manifest_sha256"]
    assert deployment["deployed_by"] == "test-author"

    later_check = verify_fixture(client, release, repo, monkeypatch)
    with Session(client.app.state.engine) as db:
        check = db.get(models.ReleaseCheck, UUID(later_check))
        check.created_at = datetime.now(UTC) + timedelta(seconds=2)
        db.commit()

    batch = upload_csv(client, feature, "customer_id,country\nC-1,ca\n")
    request = {"deployment_id": deployment["id"], "batch_id": batch["id"]}
    assert (
        client.post(
            endpoint + "/requests", json=request, headers=client.approver_headers
        ).status_code
        == 403
    )
    queued = client.post(endpoint + "/requests", json=request)
    assert queued.status_code == 202, queued.text
    assert client.post(endpoint + "/requests", json=request).json() == queued.json()
    dev_path = f"/api/features/{feature}/pipeline"
    queue_path = f"/api/features/{feature}/execution-requests"
    assert client.get(queue_path, params={"kind": "batch"}).json() == []
    assert (
        client.get(queue_path, params={"kind": "production"}).json()[0]["id"] == queued.json()["id"]
    )
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [{"country": "CA"}])
    with Session(client.app.state.engine) as db:
        git_source = GitSource(repo)
        assert execution_queue.process_next(db, git_source) is None
        completed = execution_queue.process_next(db, git_source, production_only=True)
        assert completed.state is models.ExecutionState.SUCCEEDED
        run_id = completed.pipeline_run_id
        dependency = models.ScheduleDispatch(upstream_feature_ids=[feature], freshness_minutes=60)
        upstream, reason = scheduler.upstream_publications(db, dependency, datetime.now(UTC))
        assert upstream == [] and "Waiting for a recent publication" in reason

    state = client.get(endpoint).json()
    assert state["active_deployment_id"] == deployment["id"]
    assert state["latest_published_run_id"] == run_id
    assert len(state["deployments"]) == 1
    assert state["runs"][0]["verification_id"] == promoted_check
    assert state["runs"][0]["deployment_id"] == deployment["id"]
    assert client.get(f"/api/pipeline/runs/{run_id}/output").json()["rows"] == [["CA"]]
    assert client.get(dev_path).json()["latest_published_run_id"] is None

    dev = client.post(
        dev_path + "/requests", json={"release_id": release["id"], "batch_id": batch["id"]}
    )
    assert dev.status_code == 202, dev.text
    with Session(client.app.state.engine) as db:
        assert execution_queue.process_next(db, GitSource(repo), production_only=True) is None
        completed = execution_queue.process_next(db, GitSource(repo))
        assert completed.state is models.ExecutionState.SUCCEEDED
    dev_state = client.get(dev_path).json()
    assert len(dev_state["runs"]) == 1
    assert dev_state["runs"][0]["verification_id"] == later_check
    assert dev_state["runs"][0]["deployment_id"] is None


def test_activation_supersedes_queued_work_and_older_releases_can_be_reactivated(
    client, repository, requirement, delivery_remote, monkeypatch
):
    repo, base = repository
    feature, _, _ = requirement
    first = draft_release(client, feature, base)
    promote(client, first, repo, monkeypatch)
    second = create_candidate(client, feature, first["manifest"]["commit_sha"], version="2.0.0")
    promote(client, second, repo, monkeypatch)
    endpoint = f"/api/features/{feature}/production"

    def deploy(release):
        response = client.post(endpoint + "/deployments", json={"release_id": release["id"]})
        assert response.status_code == 201, response.text
        return response.json()

    first_deployment = deploy(first)
    batch = upload_csv(client, feature, "customer_id,country\nC-3,gb\n")
    other = create(client, "/features", {"title": "Other inputs"})["id"]
    foreign_batch = upload_csv(client, other, "customer_id,country\nC-4,in\n")
    request = {"deployment_id": first_deployment["id"], "batch_id": batch["id"]}
    assert (
        client.post(
            endpoint + "/requests", json={**request, "batch_id": foreign_batch["id"]}
        ).status_code
        == 422
    )
    assert client.post(endpoint + "/requests", json=request).status_code == 202
    second_deployment = deploy(second)
    assert second_deployment["id"] > first_deployment["id"]
    assert client.post(endpoint + "/requests", json=request).status_code == 409

    with Session(client.app.state.engine) as db:
        superseded = execution_queue.process_next(db, GitSource(repo), production_only=True)
        assert superseded.state is models.ExecutionState.FAILED
        assert "active production deployment changed" in superseded.detail
        assert superseded.pipeline_run_id is None

    queued = client.post(
        endpoint + "/requests",
        json={"deployment_id": second_deployment["id"], "batch_id": batch["id"]},
    )
    assert queued.status_code == 202, queued.text
    rollback = {}

    def finish_after_rollback(*_):
        rollback.update(deploy(first))
        return [{"country": "GB"}]

    monkeypatch.setattr(verify_release, "container_rows", finish_after_rollback)
    with Session(client.app.state.engine) as db:
        completed = execution_queue.process_next(db, GitSource(repo), production_only=True)
        assert completed.state is models.ExecutionState.SUCCEEDED
        historical_run_id = completed.pipeline_run_id

    assert rollback["id"] > second_deployment["id"]
    assert rollback["release_id"] == first_deployment["release_id"]
    assert rollback["tag_sha"] == first_deployment["tag_sha"]
    state = client.get(endpoint).json()
    assert state["active_deployment_id"] == rollback["id"]
    assert state["latest_published_run_id"] is None
    assert state["runs"][0]["deployment_id"] == second_deployment["id"]
    assert client.get(f"/api/pipeline/runs/{historical_run_id}/output").json()["rows"] == [["GB"]]
    assert len(state["deployments"]) == 3
