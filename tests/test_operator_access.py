from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench.auth import COOKIE, token_digest
from etl_workbench.operators import provision


def test_anonymous_reads_and_viewer_writes_are_denied(client):
    with Session(client.app.state.engine) as db:
        token = provision(db, "read-only", ["viewer"])
    feature = client.post("/api/features", json={"title": "Restricted feed"}).json()
    path = f"/api/features/{feature['id']}"
    with TestClient(client.app, base_url="https://testserver") as browser:
        assert browser.get("/api/health").status_code == 200
        for route in (path, path + "/pipeline", path + "/releases", path + "/schedule"):
            response = browser.get(route)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
        assert browser.post("/api/auth/login", json={"token": "invalid"}).status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        assert browser.get(path, headers=headers).status_code == 200
        assert (
            browser.post("/api/features", headers=headers, json={"title": "Denied"}).status_code
            == 403
        )
        assert browser.post(path + "/schedule/queue", headers=headers).status_code == 403


def test_browser_session_checks_csrf_and_revokes_on_logout(client):
    token = client.headers["authorization"].removeprefix("Bearer ")
    with TestClient(client.app, base_url="https://testserver") as browser:
        response = browser.post("/api/auth/login", json={"token": token})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        cookie = response.headers["set-cookie"].lower()
        assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict"))
        session = response.json()
        assert session["username"] == "test-author"
        assert browser.get("/api/auth/session").json() == session
        stored_token = browser.cookies[COOKIE]
        assert stored_token != token
        with Session(client.app.state.engine) as db:
            assert db.get(m.OperatorSession, stored_token) is None
            assert db.get(m.OperatorSession, token_digest(stored_token)) is not None
        assert browser.post("/api/features", json={"title": "Needs CSRF"}).status_code == 403
        headers = {"X-CSRF-Token": session["csrf_token"]}
        assert (
            browser.post("/api/features", headers=headers, json={"title": "Signed in"}).status_code
            == 201
        )
        assert browser.post("/api/auth/logout", headers=headers).status_code == 204
        browser.cookies.set(COOKIE, stored_token, path="/api")
        assert browser.get("/api/features").status_code == 401


def test_expired_and_disabled_credentials_cannot_read_data(client):
    token = client.headers["authorization"].removeprefix("Bearer ")
    with TestClient(client.app) as browser:
        assert browser.post("/api/auth/login", json={"token": token}).status_code == 200
        with Session(client.app.state.engine) as db:
            session = db.get(m.OperatorSession, token_digest(browser.cookies[COOKIE]))
            session.expires_at = datetime.now(UTC)
            db.commit()
        assert browser.get("/api/auth/session").status_code == 401
        assert browser.post("/api/auth/login", json={"token": token}).status_code == 200
        with Session(client.app.state.engine) as db:
            account = db.scalar(
                select(m.OperatorAccount).where(m.OperatorAccount.username == "test-author")
            )
            account.enabled = False
            db.commit()
        assert browser.get("/api/features").status_code == 401
        assert client.get("/api/features").status_code == 401
