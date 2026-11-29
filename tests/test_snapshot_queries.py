import pytest
from sqlalchemy.orm import Session
from test_release_verification import create, run_batch, upload_csv, verified_candidate
from test_release_verification import repository as repository

from etl_workbench import models, snapshot_sql, verify_release


def test_feature_query_workspace_saves_revisions_and_audits_landed_snapshot(client):
    feature = create(client, "/features", {"title": "Query customers"})["id"]
    other = create(client, "/features", {"title": "Other snapshots"})["id"]
    root = f"/api/features/{feature}"
    batch = upload_csv(
        client, feature, "country,Country,column_2\nGB,UK,one\nGB,UK,two\nIN,IN,three\n"
    )
    ref = {"kind": "landed", "id": batch["id"]}
    catalog = client.get(root + "/query-snapshots").json()
    assert catalog["items"][0]["snapshot"] == ref
    assert catalog["items"][0]["sha256"] == batch["sha256"]
    schema = client.get(root + "/query-snapshots/landed/" + batch["id"]).json()
    assert schema["columns"] == [
        {"source": "country", "sql_name": "country"},
        {"source": "Country", "sql_name": "column_2_"},
        {"source": "column_2", "sql_name": "column_2"},
    ]

    sql = (
        "WITH data AS (SELECT * FROM snapshot) "
        "SELECT country, count(*) AS n FROM data GROUP BY country ORDER BY country"
    )
    query = {"name": "Rows per country", "sql": sql}
    assert (
        client.post(root + "/queries", json=query, headers=client.approver_headers).status_code
        == 403
    )
    saved = client.post(root + "/queries", json=query)
    assert saved.status_code == 201, saved.text
    current = saved.json()
    assert current["revision"] == 1
    assert client.post(root + "/queries", json=query).status_code == 409

    payload = {"snapshot": ref, "sql": sql}
    result = client.post(root + "/query-runs", json=payload, headers=client.approver_headers)
    assert result.status_code == 201, result.text
    answer = result.json()
    assert answer["columns"] == ["country", "n"]
    assert answer["rows"] == [["GB", 2], ["IN", 1]]
    assert answer["audit"]["snapshot"] == ref
    assert answer["audit"]["snapshot_sha256"] == batch["sha256"]
    assert answer["audit"]["sql"] == sql
    assert answer["audit"]["executed_by"] == "test-approver"

    changed = {**query, "sql": "SELECT count(*) AS total FROM snapshot", "revision": 1}
    path = root + "/queries/" + current["id"]
    updated = client.put(path, json=changed)
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 2
    assert client.put(path, json=changed).status_code == 409
    other_root = f"/api/features/{other}"
    assert client.put(other_root + "/queries/" + current["id"], json=changed).status_code == 404
    assert client.post(other_root + "/query-runs", json=payload).status_code == 404
    assert client.get(other_root + "/queries").json()["history"] == []
    workspace = client.get(root + "/queries").json()
    assert workspace["saved"] == [updated.json()]
    assert workspace["history"] == [answer["audit"]]


def test_curated_queries_use_verified_output_and_support_empty_results(
    client, repository, monkeypatch
):
    feature = create(client, "/features", {"title": "Curated query inputs"})["id"]
    repo, commit = repository
    release = verified_candidate(client, feature, repo, commit, monkeypatch)
    batch = upload_csv(client, feature, "key\nC-1\n")
    rows = [{"stats": {"region": "GB"}, "amount": 4}, {"stats": {"region": "GB"}, "amount": 7}]
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: rows)
    run = run_batch(client, release["id"], batch["id"], repo)
    root = f"/api/features/{feature}"
    ref = {"kind": "curated", "id": run.id}
    query = "SELECT json_extract(stats, '$.region') AS region, sum(amount) AS total FROM snapshot"
    response = client.post(root + "/query-runs", json={"snapshot": ref, "sql": query})
    assert response.status_code == 201, response.text
    assert response.json()["rows"] == [["GB", 11]]
    assert response.json()["audit"]["snapshot_sha256"] == run.output_sha256

    with Session(client.app.state.engine) as db:
        db.get(models.PipelineRun, run.id).output = [{"amount": 999}]
        db.commit()
    assert (
        client.post(root + "/query-runs", json={"snapshot": ref, "sql": query}).status_code == 409
    )
    monkeypatch.setattr(verify_release, "container_rows", lambda *_: [])
    empty_run = run_batch(client, release["id"], batch["id"], repo)
    catalog = client.get(root + "/query-snapshots", params={"kind": "curated"}).json()
    assert catalog["items"][0]["snapshot"]["id"] == empty_run.id
    result = client.post(
        root + "/query-runs",
        json={
            "snapshot": {"kind": "curated", "id": empty_run.id},
            "sql": "SELECT count(*) FROM snapshot",
        },
    )
    assert result.status_code == 201, result.text
    assert result.json()["rows"] == [[0]]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE snapshot SET country = 'CH'",
        "PRAGMA schema_version",
        "SELECT * FROM other_table",
        "SELECT country FROM snapshot; SELECT 2",
        "SELECT random()",
    ],
)
def test_snapshot_query_accepts_only_bounded_reads(sql):
    columns = snapshot_sql.query_columns(["country"], 1)
    with pytest.raises(snapshot_sql.QueryError):
        snapshot_sql.execute(sql, columns, [["GB"]])


def test_sql_preview_enforces_rows_bytes_and_execution_budget(monkeypatch):
    columns = snapshot_sql.query_columns(["country"], 120)
    rows = [["GB"]] * 120
    result = snapshot_sql.execute("SELECT * FROM snapshot", columns, rows)
    assert result.truncated and len(result.rows) == 100

    monkeypatch.setattr(snapshot_sql, "MAX_RESULT_BYTES", 80)
    result = snapshot_sql.execute("SELECT * FROM snapshot", columns, rows)
    assert result.truncated and 0 < len(result.rows) < 100

    with pytest.raises(snapshot_sql.QueryError, match="execution budget"):
        snapshot_sql.execute(
            "SELECT count(a.country) FROM snapshot AS a, snapshot AS b, snapshot AS c",
            columns,
            rows,
        )
