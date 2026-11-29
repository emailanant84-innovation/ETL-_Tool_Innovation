from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from test_release_verification import JOB, create, create_candidate, git
from test_release_verification import repository as repository
from test_release_verification import requirement as requirement

from etl_workbench.draft_git import DraftGit
from etl_workbench.git_source import sha256


def commit_payload(draft, source, message="Refine customer transformation"):
    return {"expected_head": draft["head"], "source": source, "message": message}


def test_draft_commits_leave_checkout_intact_and_feed_release(client, repository, requirement):
    repo, base = repository
    feature_id, requirement_id, _ = requirement
    path = f"/api/features/{feature_id}/code-drafts"
    payload = {"title": "Customer fields", "job_path": JOB}
    assert client.post(path, json=payload, headers=client.approver_headers).status_code == 403
    assert client.post(path, json={**payload, "job_path": "linked.py"}).status_code == 422
    assert client.post(path, json={**payload, "job_path": "../outside.py"}).status_code == 422
    response = client.post(path, json=payload)
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["base_commit"] == draft["head"] == base
    assert draft["file_exists"] and not draft["history"]
    assert draft["creator"] == "test-author"
    assert client.get(path).json()[0]["id"] == draft["id"]
    other = create(client, "/features", {"title": "Other feature"})
    assert not client.get(f"/api/features/{other['id']}/code-drafts").json()

    staged = repo / "staged.txt"
    staged.write_text("Staged locally.\n")
    git(repo, "add", staged.name)
    (repo / JOB).write_text("Uncommitted checkout changes.\n")
    status = git(repo, "status", "--porcelain")
    draft_path = f"/api/code-drafts/{draft['id']}"
    commits = draft_path + "/commits"
    response = client.post(commits, json=commit_payload(draft, "def transform(\n"))
    assert response.status_code == 422
    assert "Python syntax error on line" in response.json()["detail"]
    assert client.get(draft_path).json()["head"] == base
    assert client.post(commits, json=commit_payload(draft, draft["source"])).status_code == 422

    source = "# Approved customer mapping\n" + draft["source"]
    change = commit_payload(draft, source)
    assert client.post(commits, json=change, headers=client.approver_headers).status_code == 403
    response = client.post(commits, json=change)
    assert response.status_code == 201, response.text
    saved = response.json()
    head = saved["head"]
    assert head != base
    assert git(repo, "rev-parse", "HEAD") == base
    assert git(repo, "rev-parse", saved["branch"]) == head
    assert git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", head) == JOB
    assert git(repo, "status", "--porcelain") == status
    assert (repo / JOB).read_text() == "Uncommitted checkout changes.\n"
    assert client.post(commits, json=change).status_code == 409
    assert saved["history"][0]["author"] == "test-author"
    assert saved["history"][0]["message"] == change["message"]
    diff = client.get(
        draft_path + "/diff", params={"commit": head}, headers=client.approver_headers
    )
    assert diff.status_code == 200, diff.text
    assert "+# Approved customer mapping" in diff.json()["content"]
    assert client.get(draft_path + "/diff", params={"commit": base}).status_code == 422

    link = create(
        client,
        f"/requirements/{requirement_id}/code-links",
        {"commit_sha": head, "path": JOB, "start_line": 1, "end_line": 1},
    )
    assert (
        client.get(f"/api/code-links/{link['id']}").json()["source"]
        == "# Approved customer mapping"
    )
    candidate = create_candidate(client, feature_id, head)
    assert candidate["approved_at"] is None
    assert candidate["manifest"]["job"]["sha256"] == sha256(source.encode())
    assert candidate["manifest"]["requirements"][0]["code_links"] == [link]
    assert client.post(f"/api/releases/{candidate['id']}/verification-requests").status_code == 422


def test_new_file_on_bare_repository_allows_one_concurrent_save(
    client, repository, requirement, tmp_path, monkeypatch
):
    repo, base = repository
    bare = tmp_path / "mirror.git"
    git(repo, "clone", "--bare", str(repo), str(bare))
    monkeypatch.setenv("ETL_GIT_REPOSITORY", str(bare))
    feature_id, _, _ = requirement
    path = f"/api/features/{feature_id}/code-drafts"
    payload = {
        "title": "New job",
        "job_path": "jób files/custom.py",
        "new_file": True,
        "base_commit": base,
    }
    assert client.post(path, json={**payload, "job_path": JOB}).status_code == 422
    assert client.post(path, json={**payload, "job_path": JOB + "/nested.py"}).status_code == 422
    response = client.post(path, json=payload)
    assert response.status_code == 201, response.text
    draft = response.json()
    assert not draft["file_exists"]
    assert "def transform(spark, source_path):" in draft["source"]

    both_ready = Barrier(2)
    command = DraftGit._git

    def synchronized(self, *args, **kwargs):
        if "update-ref" in args:
            both_ready.wait(timeout=5)
        return command(self, *args, **kwargs)

    monkeypatch.setattr(DraftGit, "_git", synchronized)
    draft_path = f"/api/code-drafts/{draft['id']}"

    def save(label):
        content = draft["source"] + f"# {label}\n"
        return client.post(draft_path + "/commits", json=commit_payload(draft, content, label))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(save, ("First edit", "Second edit")))
    assert sorted(response.status_code for response in responses) == [201, 409]
    winner = next(response.json() for response in responses if response.status_code == 201)
    latest = client.get(draft_path).json()
    assert latest == winner
    assert latest["file_exists"]
    assert len(latest["history"]) == 1
    assert git(bare, "rev-parse", "HEAD") == base
    diff = client.get(draft_path + "/diff")
    assert diff.status_code == 200, diff.text
    assert "new file mode 100644" in diff.json()["content"]
