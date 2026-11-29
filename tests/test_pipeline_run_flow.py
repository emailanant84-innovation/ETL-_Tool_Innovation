from sqlalchemy.orm import Session
from test_release_verification import (
    approved_quality_release,
    create,
    create_country_mapping,
    create_quality_policy,
    create_reference_version,
    run_batch,
    upload_csv,
)
from test_release_verification import repository as repository
from test_release_verification import requirement as requirement

from etl_workbench import models, verify_release
from etl_workbench.git_source import sha256


def flow_stages(client, path):
    response = client.get(path)
    assert response.status_code == 200, response.text
    return {item["stage"]: item for item in response.json()["stages"]}


def test_run_flow_preserves_exact_mapped_data_and_a_blocked_candidate(
    client, requirement, repository, monkeypatch
):
    feature, _, _ = requirement
    repo, commit = repository
    ref = create_reference_version(client, feature, "v1", "mx")
    mapping = create_country_mapping(client, feature, "v1", ref["id"])
    policy = create_quality_policy(
        client,
        feature,
        [
            {
                "key": "customer-id",
                "title": "Customer identifier",
                "kind": "required",
                "column": "customer_id",
            }
        ],
    )
    release, passed = approved_quality_release(
        client, feature, repo, commit, policy, monkeypatch, mapping_id=mapping["id"]
    )
    assert passed == "passed"
    raw = upload_csv(client, feature, "customer_id,country\n C-001 ,ca\n")
    mapped_bytes = b"customer_id,country\r\nC-001,mx\r\n"
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [{"customer_id": "C-001"}])
    published = run_batch(client, release["id"], raw["id"], repo)
    assert published.status == "succeeded"

    def blocked_output(directory, _image, *_):
        assert (directory / "source.csv").read_bytes() == mapped_bytes
        return [{"customer_id": " ", "country": "MX"}]

    monkeypatch.setattr(verify_release, "container_rows", blocked_output)
    blocked = run_batch(client, release["id"], raw["id"], repo)
    prefix = f"/api/features/{feature}/pipeline/runs"
    path = f"{prefix}/{blocked.id}/flow"
    stages = flow_stages(client, path)
    assert list(stages) == ["raw", "mapping", "spark", "quality", "publication"]
    assert [node["status"] for node in stages.values()] == [
        "complete",
        "complete",
        "complete",
        "blocked",
        "blocked",
    ]
    assert stages["raw"]["sha256"] == raw["sha256"]
    assert stages["mapping"]["sha256"] == sha256(mapped_bytes)
    assert stages["spark"]["sha256"] == stages["quality"]["sha256"] == blocked.output_sha256
    assert stages["publication"]["sha256"] is None
    assert client.get(path + "/raw/preview").json()["rows"] == [[" C-001 ", "ca"]]
    assert client.get(path + "/mapping/preview").json()["rows"] == [["C-001", "mx"]]
    for stage in ("spark", "quality"):
        assert client.get(f"{path}/{stage}/preview").json()["rows"] == [[" ", "MX"]]
    assert client.get(path + "/publication/preview").status_code == 409
    quality = client.get(path).json()["quality_rules"]
    assert quality[0]["violations"] == 1
    assert quality[0]["severity"] == "blocking"
    assert (
        client.get(prefix.removesuffix("/runs")).json()["latest_published_run_id"] == published.id
    )
    foreign = create(client, "/features", {"title": "Unrelated feature"})["id"]
    assert client.get(f"/api/features/{foreign}/pipeline/runs/{blocked.id}/flow").status_code == 404
    assert (
        client.get(
            path + "/mapping/preview", headers={"Authorization": "Bearer invalid"}
        ).status_code
        == 401
    )

    with Session(client.app.state.engine) as db:
        db.get(models.PipelineRunTrace, blocked.id).mapped_content = b"changed\ninput\n"
        db.get(models.PipelineRun, blocked.id).output = [{"customer_id": "changed"}]
        db.delete(db.get(models.PipelineRunTrace, published.id))
        db.commit()
    assert client.get(path + "/mapping/preview").status_code == 409
    assert client.get(path + "/spark/preview").status_code == 409
    historic = f"{prefix}/{published.id}/flow"
    assert flow_stages(client, historic)["mapping"]["status"] == "not_recorded"
    assert client.get(historic + "/mapping/preview").status_code == 409
    assert client.get(historic + "/publication/preview").json()["rows"] == [["C-001"]]


def test_run_flow_attributes_upstream_and_spark_failures(
    client, requirement, repository, monkeypatch
):
    feature, _, _ = requirement
    repo, commit = repository
    ref = create_reference_version(client, feature, "v1", "mx")
    mapping = create_country_mapping(client, feature, "v1", ref["id"])
    policy = create_quality_policy(
        client,
        feature,
        [{"key": "row-count", "title": "One row", "kind": "min_rows", "minimum": 1}],
    )
    release, passed = approved_quality_release(
        client, feature, repo, commit, policy, monkeypatch, mapping_id=mapping["id"]
    )
    assert passed == "passed"
    wrong_header = upload_csv(client, feature, "id,state\n1,CA\n")
    mapped_input = upload_csv(client, feature, "customer_id,country\nC-001,ca\n")

    def spark_failed(*_):
        raise verify_release.VerificationError("The execution container timed out.")

    monkeypatch.setattr(verify_release, "container_rows", spark_failed)
    invalid = run_batch(client, release["id"], wrong_header["id"], repo)
    crashed = run_batch(client, release["id"], mapped_input["id"], repo)
    prefix = f"/api/features/{feature}/pipeline/runs"
    invalid_path = f"{prefix}/{invalid.id}/flow"
    invalid_stages = flow_stages(client, invalid_path)
    assert invalid_stages["mapping"]["status"] == "failed"
    assert "Missing mapping source fields" in invalid_stages["mapping"]["detail"]
    assert invalid_stages["spark"]["status"] == "not_reached"
    assert client.get(invalid_path + "/mapping/preview").status_code == 409
    crashed_path = f"{prefix}/{crashed.id}/flow"
    crashed_stages = flow_stages(client, crashed_path)
    assert crashed_stages["mapping"]["status"] == "complete"
    assert crashed_stages["spark"]["status"] == "failed"
    assert crashed_stages["quality"]["status"] == "not_reached"
    assert client.get(crashed_path + "/mapping/preview").json()["rows"] == [["C-001", "mx"]]
    assert client.get(crashed_path + "/spark/preview").status_code == 409
