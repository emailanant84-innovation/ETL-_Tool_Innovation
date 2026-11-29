from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session
from test_production_execution import promote
from test_release_delivery import delivery_remote as delivery_remote
from test_release_verification import (
    create,
    create_candidate,
    run_batch,
    save_schedule,
    upload_csv,
)
from test_release_verification import repository as repository

from etl_workbench import models, scheduler, verify_release
from etl_workbench.git_source import GitSource

PROFILE = {"profile": "production"}


def activate(client, feature_id, release):
    response = client.post(
        f"/api/features/{feature_id}/production/deployments", json={"release_id": release["id"]}
    )
    assert response.status_code == 201, response.text
    return response.json()


def configure(client, feature_id, **settings):
    path = f"/api/features/{feature_id}/schedule"
    response = client.put(path, params=PROFILE, json={"interval_minutes": 60, **settings})
    assert response.status_code == 200, response.text
    return path, response.json()


def test_production_schedule_requires_fresh_output_from_active_upstream_deployment(
    client, repository, delivery_remote, monkeypatch
):
    repo, sha = repository
    upstream = create(client, "/features", {"title": "Production upstream"})["id"]
    downstream = create(client, "/features", {"title": "Production downstream"})["id"]
    release_up = create_candidate(client, upstream, sha)
    release_down = create_candidate(client, downstream, sha)
    for release in (release_up, release_down):
        promote(client, release, repo, monkeypatch)
    first_up = activate(client, upstream, release_up)
    deployed_down = activate(client, downstream, release_down)

    up_path, up_schedule = configure(client, upstream, priority=1)
    down_path, down_schedule = configure(
        client, downstream, priority=100, upstream_feature_ids=[upstream], freshness_minutes=5
    )
    dev_schedule = save_schedule(
        client, upstream, release_up["id"], enabled=False, upstream_feature_ids=[downstream]
    )
    assert client.get(up_path).json()["schedule"]["id"] == dev_schedule["id"]
    assert client.get(up_path, params=PROFILE).json()["schedule"]["id"] == up_schedule["id"]
    cycle = client.put(
        up_path, params=PROFILE, json={"interval_minutes": 60, "upstream_feature_ids": [downstream]}
    )
    assert cycle.status_code == 422 and "cycle" in cycle.json()["detail"]

    raw_up = upload_csv(client, upstream, "customer_id,country\nUP,gb\n")
    upload_csv(client, downstream, "customer_id,country\nDOWN,in\n")
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [{"ok": True}])
    assert run_batch(client, release_up["id"], raw_up["id"], repo).status.value == "succeeded"

    now = datetime.now(UTC)
    with Session(client.app.state.engine) as db:
        for item in (up_schedule, down_schedule):
            db.get(models.ProductionSchedule, UUID(item["id"])).next_due_at = now - timedelta(
                hours=3
            )
        db.commit()
        git = GitSource(repo)
        assert scheduler.dispatch_next(db, git, now) is None
        run_up = scheduler.dispatch_next(db, git, now, production_only=True)
    assert run_up is not None
    up_status = client.get(up_path, params=PROFILE).json()
    assert up_status["dispatches"][0]["automatic"] is True
    assert up_status["dispatches"][0]["deployment_id"] == first_up["id"]
    assert datetime.fromisoformat(up_status["schedule"]["next_due_at"]) > now
    waiting = client.get(down_path, params=PROFILE).json()["dispatches"][0]
    assert waiting["status"] == "queued"
    assert "recent production publication" in waiting["detail"]

    replacement = create_candidate(client, upstream, sha, version="2.0.0")
    promote(client, replacement, repo, monkeypatch)
    second_up = activate(client, upstream, replacement)
    with Session(client.app.state.engine) as db:
        git = GitSource(repo)
        assert scheduler.dispatch_next(db, git, now, production_only=True) is None
        assert db.get(models.PipelineRun, run_up).deployment_id == first_up["id"]

    manual_up = client.post(up_path + "/queue", params=PROFILE)
    assert manual_up.status_code == 201, manual_up.text
    assert manual_up.json()["deployment_id"] == second_up["id"]
    with Session(client.app.state.engine) as db:
        refreshed = scheduler.dispatch_next(db, GitSource(repo), now, production_only=True)
        assert refreshed is not None
        output = db.get(models.PipelineRun, refreshed)
        completed = output.finished_at
        output.finished_at = now - timedelta(minutes=10)
        db.commit()
        assert scheduler.dispatch_next(db, GitSource(repo), now, production_only=True) is None
        output.finished_at = completed
        db.commit()
        lower_priority = client.post(up_path + "/queue", params=PROFILE)
        assert lower_priority.status_code == 201, lower_priority.text
        run_down = scheduler.dispatch_next(db, GitSource(repo), now, production_only=True)

    executed = client.get(down_path, params=PROFILE).json()["dispatches"][0]
    assert executed["id"] == waiting["id"]
    assert executed["status"] == "succeeded"
    assert executed["deployment_id"] == deployed_down["id"]
    assert executed["pipeline_run_id"] == run_down
    assert executed["upstream_runs"] == [{"feature_id": upstream, "run_id": refreshed}]
    queued_up = client.get(up_path, params=PROFILE).json()["dispatches"][0]
    assert queued_up["id"] == lower_priority.json()["id"] and queued_up["status"] == "queued"


def test_production_schedule_rejects_superseded_work_and_controls_its_own_queue(
    client, repository, delivery_remote, monkeypatch
):
    repo, sha = repository
    feature = create(client, "/features", {"title": "Production schedule controls"})["id"]
    endpoint = f"/api/features/{feature}/schedule"
    assert client.put(endpoint, params=PROFILE, json={"interval_minutes": 60}).status_code == 409
    release = create_candidate(client, feature, sha)
    promote(client, release, repo, monkeypatch)
    active = activate(client, feature, release)
    _, schedule = configure(client, feature)
    assert schedule["release_id"] is None
    assert (
        client.put(
            endpoint, params=PROFILE, json={"interval_minutes": 60, "release_id": release["id"]}
        ).status_code
        == 422
    )

    queued = client.post(endpoint + "/queue", params=PROFILE)
    assert queued.status_code == 201
    assert queued.json()["deployment_id"] == active["id"]
    assert client.post(endpoint + "/queue", params=PROFILE).status_code == 409
    assert (
        client.post(
            endpoint + "/queue", params=PROFILE, headers=client.approver_headers
        ).status_code
        == 403
    )

    newer = create_candidate(client, feature, sha, version="2.0.0")
    promote(client, newer, repo, monkeypatch)
    current = activate(client, feature, newer)
    with Session(client.app.state.engine) as db:
        assert scheduler.dispatch_next(db, GitSource(repo), production_only=True) is None
    rejected = client.get(endpoint, params=PROFILE).json()["dispatches"][0]
    assert rejected["status"] == "failed"
    assert rejected["pipeline_run_id"] is None
    assert "active production deployment changed" in rejected["detail"]

    # A due request can queue before its source batch arrives.
    with Session(client.app.state.engine) as db:
        db.get(models.ProductionSchedule, UUID(schedule["id"])).next_due_at = datetime.now(UTC)
        db.commit()
        assert scheduler.dispatch_next(db, GitSource(repo), production_only=True) is None
    waiting = client.get(endpoint, params=PROFILE).json()["dispatches"][0]
    assert waiting["deployment_id"] == current["id"] and waiting["automatic"] is True
    assert waiting["status"] == "queued"
    paused = client.patch(endpoint + "/state", params=PROFILE, json={"enabled": False})
    assert paused.json()["next_due_at"] is None
    status = client.get(endpoint, params=PROFILE).json()["dispatches"][0]
    assert status["id"] == waiting["id"] and status["status"] == "cancelled"

    manual = client.post(endpoint + "/queue", params=PROFILE).json()
    cancel = f"/api/schedule-dispatches/{manual['id']}/cancel"
    assert client.post(cancel).status_code == 404
    assert client.post(cancel, params=PROFILE).json()["status"] == "cancelled"
    resumed = client.patch(endpoint + "/state", params=PROFILE, json={"enabled": True})
    assert resumed.json()["next_due_at"]
    assert client.get(endpoint).json() == {"schedule": None, "dispatches": []}
