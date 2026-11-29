from test_release_verification import create, upload_csv
from test_release_verification import requirement as requirement


def test_sql_validation_pins_revision_and_records_snapshot_evidence(client, requirement):
    feature, technical, design = requirement
    path = f"/features/{feature}"
    batch = upload_csv(client, feature, "country\nGB\nIN\n")
    ref = {"kind": "landed", "id": batch["id"]}
    sql = "SELECT count(*) FROM snapshot WHERE country = 'US'"
    query = create(client, path + "/queries", {"name": "Check countries", "sql": sql})
    payload = {
        "name": "Unexpected country count",
        "query_id": query["id"],
        "query_revision": 1,
        "expected_count": 0,
        "requirement_ids": [technical],
    }
    endpoint = path + "/sql-checks"
    assert (
        client.post("/api" + endpoint, json=payload, headers=client.approver_headers).status_code
        == 403
    )
    assert (
        client.post("/api" + endpoint, json={**payload, "requirement_ids": [design]}).status_code
        == 422
    )
    check = create(client, endpoint, payload)
    assert check["sql"] == sql and check["requirement_ids"] == [technical]
    updated = client.put(
        f"/api{path}/queries/{query['id']}",
        json={"name": "Check countries", "revision": 1, "sql": "SELECT count(*) FROM snapshot"},
    )
    assert updated.status_code == 200, updated.text
    assert client.post("/api" + endpoint, json=payload).status_code == 409

    run_path = f"{endpoint}/{check['id']}/runs"
    assert (
        client.post(
            "/api" + run_path, json={"snapshot": ref}, headers=client.approver_headers
        ).status_code
        == 403
    )
    passed = create(client, run_path, {"snapshot": ref})
    assert passed["outcome"] == "passed"
    assert passed["observed_count"] == 0
    assert passed["snapshot_sha256"] == batch["sha256"]
    assert passed["snapshot"] == ref
    assert passed["executed_by"] == "test-author"

    newer_batch = upload_csv(client, feature, "country\nUS\nGB\n")
    failed = create(client, run_path, {"snapshot": {"kind": "landed", "id": newer_batch["id"]}})
    assert failed["outcome"] == "failed"
    assert failed["observed_count"] == 1
    assert failed["snapshot_sha256"] == newer_batch["sha256"]
    another = create(client, "/features", {"title": "Other feature"})["id"]
    foreign = upload_csv(client, another, "country\nGB\n")
    assert (
        client.post(
            "/api" + run_path,
            json={"snapshot": {"kind": "landed", "id": foreign["id"]}},
        ).status_code
        == 404
    )
    other_checks = f"/api/features/{another}/sql-checks"
    assert (
        client.post(f"{other_checks}/{check['id']}/runs", json={"snapshot": ref}).status_code == 404
    )
    assert client.get(other_checks).json() == {"checks": [], "evidence": []}
    workspace = client.get("/api" + endpoint).json()
    assert workspace["checks"] == [check]
    assert workspace["evidence"] == [failed, passed]


def test_sql_validation_records_blocked_runs_for_invalid_result_and_denied_statement(
    client, requirement
):
    feature, technical, _ = requirement
    path = f"/features/{feature}"
    batch = upload_csv(client, feature, "country\nGB\nIN\n")
    for sql in ("SELECT country FROM snapshot", "UPDATE snapshot SET country = 'CA'"):
        query = create(client, path + "/queries", {"name": sql, "sql": sql})
        check = create(
            client,
            path + "/sql-checks",
            {
                "name": "Check result",
                "query_id": query["id"],
                "query_revision": 1,
                "requirement_ids": [technical],
            },
        )
        evidence = create(
            client,
            f"{path}/sql-checks/{check['id']}/runs",
            {
                "snapshot": {"kind": "landed", "id": batch["id"]},
            },
        )
        assert evidence["outcome"] == "blocked"
        assert evidence["observed_count"] is None
        assert evidence["snapshot_sha256"] == batch["sha256"]

    assert client.get(f"/api/pipeline/batches/{batch['id']}/preview").json()["rows"] == [
        ["GB"],
        ["IN"],
    ]
