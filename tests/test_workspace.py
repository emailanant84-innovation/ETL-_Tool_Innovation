from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from etl_workbench.main import create_app

STAGES = [
    "engagement",
    "script_plan",
    "script_review",
    "script_execution",
    "script_findings",
    "final_review",
]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = f"sqlite:///{tmp_path / 'workbench.sqlite3'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    with TestClient(create_app()) as test_client:
        yield test_client


def create(client: TestClient, path: str, payload: dict) -> dict:
    response = client.post("/api" + path, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def create_subtask(client: TestClient, story_id: str, kind: str, title: str) -> dict:
    return create(client, f"/stories/{story_id}/subtasks", {"title": title, "kind": kind})


def test_feature_has_fixed_validation_epic_and_multiple_stories(client: TestClient):
    feature = create(client, "/features", {"title": "Normalize customer feed"})
    path = f"/features/{feature['id']}"
    assert feature["status"] == "todo"
    assert [task["stage"] for task in feature["validation_epic"]["tasks"]] == STAGES

    story = create(client, path + "/stories", {"title": "Map customer fields"})
    another_story = create(client, path + "/stories", {"title": "Land extract"})
    req = create_subtask(client, story["id"], "technical_requirement", "Require an identifier")
    design = create_subtask(client, story["id"], "design", "Design the lookup")

    assert (
        client.patch(
            f"/api/stories/{story['id']}/status",
            json={"status": "in_progress"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/subtasks/{req['id']}/status",
            json={"status": "in_review"},
        ).status_code
        == 200
    )

    latest = client.get("/api" + path).json()
    by_id = {item["id"]: item for item in latest["stories"]}
    assert set(by_id) == {story["id"], another_story["id"]}
    assert by_id[story["id"]]["status"] == "in_progress"
    children = {item["id"]: item for item in by_id[story["id"]]["subtasks"]}
    assert children[req["id"]]["status"] == "in_review"
    assert children[design["id"]]["kind"] == "design"
    assert latest["validation_epic"] == feature["validation_epic"]
    assert (
        client.post("/api" + path + "/validation-tasks", json={"title": "Extra"}).status_code == 404
    )


def test_plan_records_status_and_brief_completion_notes(client: TestClient):
    feature = create(client, "/features", {"title": "Validate customer feed"})
    path = f"/api/features/{feature['id']}/script-plan"
    payload = {"status": "complete", "completion_note": "Source samples and checks reviewed."}
    response = client.put(path, json=payload)
    assert response.status_code == 200
    assert response.json()["stage"] == "script_plan"
    for key, value in payload.items():
        assert response.json()[key] == value
    assert client.put(path, json={**payload, "requirement_ids": []}).status_code == 422
    assert client.put(path, json={**payload, "completion_note": "x" * 501}).status_code == 422


def test_script_links_only_same_feature_requirements_and_keeps_runs_separate(client: TestClient):
    feature = create(client, "/features", {"title": "Customer feed"})
    other = create(client, "/features", {"title": "Order feed"})
    path = f"/features/{feature['id']}"
    other_path = f"/features/{other['id']}"
    story = create(client, path + "/stories", {"title": "Customer story"})
    other_story = create(client, other_path + "/stories", {"title": "Order story"})
    first = create_subtask(client, story["id"], "technical_requirement", "Require customer ID")
    second = create_subtask(client, story["id"], "technical_requirement", "Validate customer code")
    design = create_subtask(client, story["id"], "design", "Customer schema")
    foreign = create_subtask(client, other_story["id"], "technical_requirement", "Order schema")
    ids = [first["id"], second["id"]]
    payload = {"title": "Check normalized rows", "source": "def test_rows():\n    assert True\n"}

    for invalid in [[], [first["id"], first["id"]], [design["id"]], [foreign["id"]]]:
        response = client.post(
            "/api" + path + "/scripts", json={**payload, "requirement_ids": invalid}
        )
        assert response.status_code == 422
    assert client.get("/api" + path).json()["scripts"] == []

    script = create(client, path + "/scripts", {**payload, "requirement_ids": ids})
    assert set(script["requirement_ids"]) == set(ids)
    assert script["source"] == payload["source"]
    extra = create(
        client, path + "/scripts", {**payload, "title": "Extra check", "requirement_ids": ids}
    )
    run = create(
        client,
        f"/scripts/{script['id']}/runs",
        {"outcome": "passed", "notes": "Matched the validation fixture."},
    )
    assert client.get("/api" + path + "/runs").json() == [run]
    assert client.get("/api" + other_path + "/runs").json() == []
    scripts = client.get("/api" + path).json()["scripts"]
    assert {item["id"]: item for item in scripts} == {script["id"]: script, extra["id"]: extra}


def test_multiple_findings_are_kept_under_script_findings(client: TestClient):
    feature = create(client, "/features", {"title": "Customer feed"})
    path = f"/features/{feature['id']}"
    first = create(client, path + "/findings", {"title": "Unexpected nulls"})
    second = create(client, path + "/findings", {"title": "Unmapped codes"})
    result = client.patch(f"/api/findings/{first['id']}/status", json={"status": "complete"})
    assert result.status_code == 200
    saved = client.get("/api" + path).json()["findings"]
    assert {item["id"]: item for item in saved} == {
        first["id"]: result.json(),
        second["id"]: second,
    }
