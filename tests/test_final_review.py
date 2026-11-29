from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from sqlalchemy.orm import Session
from test_release_verification import create, upload_csv
from test_release_verification import repository as repository
from test_release_verification import requirement as requirement
from test_script_execution import approve, pin_script, queue

from etl_workbench import models, script_execution
from etl_workbench.git_source import GitSource


def final_task(client, feature):
    tasks = client.get(f"/api/features/{feature}").json()["validation_epic"]["tasks"]
    return next(task for task in tasks if task["stage"] == "final_review")


def test_review_signs_the_displayed_evidence_and_preserves_history(client, requirement):
    feature, technical, _ = requirement
    path = f"/features/{feature}"
    review = f"/api{path}/final-review"

    def get_review():
        return client.get(review).json()

    task_path = f"/api/validation-tasks/{final_task(client, feature)['id']}/status"
    current = get_review()
    assert current["readiness"]["uncovered_requirements"] == 1
    assert client.patch(task_path, json={"status": "complete"}).status_code == 409
    assert (
        client.post(
            review + "/signoffs", json={"evidence_sha256": current["evidence_sha256"]}
        ).status_code
        == 409
    )

    manual = create(
        client,
        path + "/scripts",
        {"title": "Review raw delivery", "source": "assert True", "requirement_ids": [technical]},
    )
    manual_run = f"/scripts/{manual['id']}/runs"
    finding = create(client, path + "/findings", {"title": "Unexpected country code"})
    finding_path = f"/api/findings/{finding['id']}/status"
    query = create(
        client,
        path + "/queries",
        {
            "name": "Find invalid countries",
            "sql": "SELECT count(*) FROM snapshot WHERE country = 'ZZ'",
        },
    )
    check = create(
        client,
        path + "/sql-checks",
        {
            "name": query["name"],
            "query_id": query["id"],
            "query_revision": 1,
            "requirement_ids": [technical],
        },
    )
    assert get_review()["readiness"]["checks_without_results"] == 2
    create(client, manual_run, {"outcome": "blocked", "notes": "Fixture unavailable"})
    invalid = upload_csv(client, feature, "country\nZZ\n")
    valid = upload_csv(client, feature, "country\nGB\n")
    sql_run = f"{path}/sql-checks/{check['id']}/runs"
    create(client, sql_run, {"snapshot": {"kind": "landed", "id": invalid["id"]}})
    blockers = get_review()["readiness"]
    assert (blockers["open_findings"], blockers["blocked_checks"], blockers["failed_checks"]) == (
        1,
        1,
        1,
    )

    create(client, manual_run, {"outcome": "passed", "notes": "Reviewed the fixture"})
    passing_sql = create(client, sql_run, {"snapshot": {"kind": "landed", "id": valid["id"]}})
    assert client.patch(finding_path, json={"status": "complete"}).status_code == 200
    ready = get_review()
    assert ready["state"] == "ready"
    payload = {"evidence_sha256": ready["evidence_sha256"], "note": "Reviewed with source owners"}
    assert (
        client.post(review + "/signoffs", json=payload, headers=client.approver_headers).status_code
        == 403
    )
    assert (
        client.post(review + "/signoffs", json={**payload, "evidence_sha256": "a" * 64}).status_code
        == 409
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(lambda _: client.post(review + "/signoffs", json=payload), range(2))
        )
    assert sorted(response.status_code for response in responses) == [200, 201]
    signed = responses[0].json()
    assert signed == responses[1].json()
    assert signed["reviewed_by"] == "test-author"
    assert get_review()["state"] == "signed_off"
    assert final_task(client, feature)["status"] == "complete"

    # Even resolving a reopened finding requires sign-off again.
    client.patch(finding_path, json={"status": "in_progress"}).raise_for_status()
    assert get_review()["state"] == "review_required"
    client.patch(finding_path, json={"status": "complete"}).raise_for_status()
    assert final_task(client, feature)["status"] == "in_progress"
    assert get_review()["state"] == "review_required"
    create(client, manual_run, {"outcome": "failed", "notes": "Later delivery differed"})
    assert client.post(review + "/signoffs", json=payload).status_code == 409
    history_url = review + "/signoffs/" + signed["id"]
    history = client.get(history_url).json()
    assert history["evidence"] == ready["evidence"]
    assert history["evidence"]["checks"][1]["evidence"]["id"] == passing_sql["id"]
    another = create(client, "/features", {"title": "Another feature"})["id"]
    assert (
        client.get(f"/api/features/{another}/final-review/signoffs/{signed['id']}").status_code
        == 404
    )


def test_review_uses_worker_evidence_for_committed_scripts(
    client, requirement, repository, monkeypatch
):
    feature, technical, _ = requirement
    repo, _ = repository
    monkeypatch.setenv("ETL_VALIDATION_IMAGE_ID", "sha256:" + "a" * 64)
    script = pin_script(
        client,
        feature,
        technical,
        repo,
        "def validate(spark, path):\n    return True\n",
        runtime="pyspark",
    )
    path = f"/features/{feature}"
    review = f"/api{path}/final-review"
    task = final_task(client, feature)
    with Session(client.app.state.engine) as db:
        db.get(models.ValidationTask, UUID(task["id"])).status = models.TaskStatus.COMPLETE
        db.commit()
    assert client.get(review).json()["state"] == "legacy"
    assert final_task(client, feature)["status"] == "in_progress"
    create(client, f"/scripts/{script['id']}/runs", {"outcome": "passed"})
    approve(client, script["id"])
    batch = upload_csv(client, feature, "country\nGB\n")
    endpoint = f"/api{path}/scripts/{script['id']}/executions"
    run = queue(client, endpoint, {"kind": "landed", "id": batch["id"]})
    assert client.get(review).json()["readiness"]["checks_without_results"] == 1
    monkeypatch.setattr(
        script_execution, "run_container", lambda *_: b"WORKBENCH_VALIDATION passed\n"
    )
    with Session(client.app.state.engine) as db:
        script_execution.process_next(db, GitSource(repo))
    current = client.get(review).json()
    assert current["readiness"]["ready"]
    check = current["evidence"]["checks"][0]
    assert check["kind"] == "pyspark"
    assert check["evidence"]["id"] == run["id"]
    assert check["evidence"]["snapshot_sha256"] == batch["sha256"]
    create(client, path + "/final-review/signoffs", {"evidence_sha256": current["evidence_sha256"]})
    queue(client, endpoint, {"kind": "landed", "id": batch["id"]})
    monkeypatch.setattr(
        script_execution, "run_container", lambda *_: b"WORKBENCH_VALIDATION failed\n"
    )
    with Session(client.app.state.engine) as db:
        script_execution.process_next(db, GitSource(repo))
    updated = client.get(review).json()
    assert updated["state"] == "review_required"
    assert updated["readiness"]["failed_checks"] == 1
