import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy.orm import Session
from test_production_execution import promote
from test_production_scheduling import PROFILE, activate, configure
from test_release_delivery import delivery_remote as delivery_remote
from test_release_verification import (
    IMAGE_ID,
    JOB,
    create,
    create_candidate,
    execution_requests,
    git,
    run_batch,
    upload_csv,
    verified_candidate,
)
from test_release_verification import repository as repository
from test_release_verification import requirement as requirement

from etl_workbench import execution_queue, models, scheduler, verify_release
from etl_workbench.git_source import GitSource


def queue_batch(client, feature, release, batch):
    response = client.post(
        f"/api/features/{feature}/pipeline/requests",
        json={"release_id": release["id"], "batch_id": batch["id"]},
    )
    assert response.status_code == 202, response.text


def test_stop_active_manual_run_preserves_the_previous_publication(
    client, requirement, repository, monkeypatch
):
    feature, _, _ = requirement
    repo, commit = repository
    release = verified_candidate(client, feature, repo, commit, monkeypatch)
    batch = upload_csv(client, feature, "country\nGB\n")
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [{"country": "GB"}])
    published = run_batch(client, release["id"], batch["id"], repo)
    path = f"/api/features/{feature}/pipeline"
    assert client.post(f"{path}/runs/{published.id}/stop").status_code == 409
    queue_batch(client, feature, release, batch)
    entered, resume = Event(), Event()

    def executing(_directory, _image, check_stop):
        entered.set()
        assert resume.wait(10), "Test never requested a stop."
        check_stop()
        pytest.fail("The worker should have observed the stop request.")

    monkeypatch.setattr(verify_release, "container_rows", executing)

    def worker():
        with Session(client.app.state.engine) as db:
            return execution_queue.process_next(db, GitSource(repo)).state

    with ThreadPoolExecutor(max_workers=3) as pool:
        execution = pool.submit(worker)
        try:
            assert entered.wait(10)
            run = client.get(path).json()["runs"][0]
            assert run["status"] == "running" and run["can_stop"]
            stop = f"{path}/runs/{run['id']}/stop"
            assert client.post(stop, headers=client.approver_headers).status_code == 403
            other = create(client, "/features", {"title": "Another feature"})["id"]
            wrong_feature = f"/api/features/{other}/pipeline/runs/{run['id']}/stop"
            assert client.post(wrong_feature).status_code == 404
            stops = list(pool.map(lambda _: client.post(stop), range(2)))
            assert [response.status_code for response in stops] == [202, 202]
            first, second = [response.json() for response in stops]
            assert first["stop_requested_at"] == second["stop_requested_at"]
            assert first["stop_requested_by"] == "test-author"
            assert first["status"] == "stopping" and not second["can_stop"]
            assert execution_requests(client, feature, "batch")[0]["stopping"]
        finally:
            resume.set()
        assert execution.result(timeout=10) == models.ExecutionState.CANCELLED

    stopped = client.get(path).json()
    assert stopped["runs"][0]["status"] == "stopped"
    assert stopped["runs"][0]["output_sha256"] is None
    assert stopped["latest_published_run_id"] == published.id
    assert client.post(stop).json()["stop_requested_at"] == first["stop_requested_at"]


def test_stop_wins_over_late_output_from_a_scheduled_production_run(
    client, requirement, repository, delivery_remote, monkeypatch
):
    feature, _, _ = requirement
    repo, commit = repository
    release = create_candidate(client, feature, commit)
    promote(client, release, repo, monkeypatch)
    deployment = activate(client, feature, release)
    batch = upload_csv(client, feature, "country\nGB\n")
    path, _ = configure(client, feature, source_batch_id=batch["id"], enabled=False)
    assert client.post(path + "/queue", params=PROFILE).status_code == 201

    def late_candidate(*_):
        active = client.get(path, params=PROFILE).json()["dispatches"][0]
        assert active["status"] == "running" and active["can_stop"]
        response = client.post(
            f"/api/features/{feature}/pipeline/runs/{active['pipeline_run_id']}/stop"
        )
        assert response.status_code == 202, response.text
        return [{"country": "should never publish"}]

    monkeypatch.setattr(verify_release, "container_rows", late_candidate)
    with Session(client.app.state.engine) as db:
        run_id = scheduler.dispatch_next(db, GitSource(repo), production_only=True)
        assert db.get(models.PipelineRun, run_id).output is None
    result = client.get(path, params=PROFILE).json()["dispatches"][0]
    assert result["status"] == "stopped"
    assert result["deployment_id"] == deployment["id"]
    assert not result["can_stop"]
    assert (
        client.get(f"/api/features/{feature}/production").json()["latest_published_run_id"] is None
    )
    assert client.get(f"/api/pipeline/runs/{run_id}/output").status_code == 409
    assert client.post(path + "/queue", params=PROFILE).status_code == 201


@pytest.mark.skipif(not IMAGE_ID, reason="Set ETL_TEST_SPARK_IMAGE_ID to an available Spark image.")
def test_worker_removes_the_running_spark_container_on_stop(
    client, requirement, repository, monkeypatch
):
    feature, _, _ = requirement
    repo, _ = repository
    (repo / JOB).write_text(
        "from time import sleep\n"
        "def transform(spark, source_path):\n"
        "    sleep(90)\n"
        "    return spark.range(1)\n"
    )
    git(repo, "add", JOB)
    git(repo, "commit", "-qm", "Simulate a long-running PySpark job")
    release = verified_candidate(client, feature, repo, git(repo, "rev-parse", "HEAD"), monkeypatch)
    batch = upload_csv(client, feature, "country\nGB\n")
    queue_batch(client, feature, release, batch)
    root = f"/api/features/{feature}/pipeline"

    def containers(*args):
        return set(
            subprocess.check_output(
                ["docker", "ps", "--no-trunc", "--quiet", "--filter", "name=etl-job-", *args],
                text=True,
            ).splitlines()
        )

    prior = containers("--all")
    with subprocess.Popen(
        [sys.executable, "-m", "etl_workbench.worker", "--once"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=os.environ.copy(),
    ) as worker:
        try:
            deadline = time.monotonic() + 30
            running = set()
            while time.monotonic() < deadline and worker.poll() is None:
                running = containers() - prior
                if running:
                    break
                time.sleep(0.15)
            assert len(running) == 1, "The pipeline did not start a new Spark container."
            run = client.get(root).json()["runs"][0]
            assert client.post(f"{root}/runs/{run['id']}/stop").status_code == 202
            message, _ = worker.communicate(timeout=20)
            assert "cancelled" in message, message
            assert not running & containers("--all")
        finally:
            if worker.poll() is None:
                worker.kill()
            leftover = containers("--all") - prior
            if leftover:
                subprocess.run(["docker", "rm", "-f", *leftover], check=True, capture_output=True)
    current = client.get(root).json()
    assert current["runs"][0]["status"] == "stopped"
    assert current["latest_published_run_id"] is None
