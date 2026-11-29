"""Operator token authentication and browser session authorization."""

import re
from datetime import UTC, datetime, timedelta
from secrets import compare_digest, token_urlsafe
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, SecretStr
from sqlalchemy import delete, select

from etl_workbench import models as m
from etl_workbench.database import Db
from etl_workbench.git_source import sha256
from etl_workbench.schemas import as_utc

COOKIE = "workbench_session"
SESSION_AGE = timedelta(hours=8)
TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")
router = APIRouter(prefix="/api/auth", tags=["Operator authentication"])
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


class Login(BaseModel):
    token: SecretStr


class SessionView(BaseModel):
    id: UUID
    username: str
    roles: list[m.OperatorRole]
    csrf_token: str | None


def issue_token() -> str:
    return token_urlsafe(32)


def token_digest(token: str) -> str:
    return sha256(token.encode())


def token_account(db: Db, token: str) -> m.OperatorAccount | None:
    if TOKEN_FORMAT.fullmatch(token) is None:
        return None
    return db.scalar(
        select(m.OperatorAccount).where(
            m.OperatorAccount.token_sha256 == token_digest(token),
            m.OperatorAccount.enabled.is_(True),
        )
    )


def csrf_for(token: str) -> str:
    return token_digest("csrf:" + token)


def unauthenticated() -> HTTPException:
    return HTTPException(
        401, "Sign in with an operator token.", headers={"WWW-Authenticate": "Bearer"}
    )


def authenticated(request: Request, db: Db, bearer: Bearer) -> m.OperatorAccount:
    if "authorization" in request.headers:
        account = token_account(db, bearer.credentials) if bearer else None
        if account is None:
            raise unauthenticated()
        return account

    token = request.cookies.get(COOKIE, "")
    if TOKEN_FORMAT.fullmatch(token) is None:
        raise unauthenticated()
    session = db.get(m.OperatorSession, token_digest(token))
    if (
        session is None
        or as_utc(session.expires_at) <= datetime.now(UTC)
        or not session.account.enabled
        or session.credential_sha256 != session.account.token_sha256
    ):
        raise unauthenticated()
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        csrf = request.headers.get("x-csrf-token", "")
        if len(csrf) != 64 or not compare_digest(csrf.encode(), csrf_for(token).encode()):
            raise HTTPException(403, "The session check failed. Refresh and try again.")
    request.state.session_token = token
    return session.account


AUTHENTICATED = Depends(authenticated)
Actor = Annotated[m.OperatorAccount, AUTHENTICATED]


def check_role(actor: m.OperatorAccount, role: m.OperatorRole) -> None:
    if role.value not in actor.roles:
        raise HTTPException(403, f"This action requires the {role.value} role.")


def require_role(role: m.OperatorRole):
    def allowed(actor: Actor):
        check_role(actor, role)

    return Depends(allowed)


AUTHOR = require_role(m.OperatorRole.AUTHOR)
VALIDATOR = require_role(m.OperatorRole.VALIDATOR)
OPERATOR = require_role(m.OperatorRole.OPERATOR)
APPROVER = require_role(m.OperatorRole.APPROVER)


def session_view(account: m.OperatorAccount, token: str | None) -> SessionView:
    return SessionView(
        id=account.id,
        username=account.username,
        roles=account.roles,
        csrf_token=csrf_for(token) if token else None,
    )


@router.post("/login", response_model=SessionView)
def login(payload: Login, request: Request, response: Response, db: Db):
    account = token_account(db, payload.token.get_secret_value())
    if account is None:
        raise unauthenticated()
    now = datetime.now(UTC)
    token = issue_token()
    db.execute(delete(m.OperatorSession).where(m.OperatorSession.expires_at <= now))
    previous = request.cookies.get(COOKIE, "")
    if TOKEN_FORMAT.fullmatch(previous):
        db.execute(
            delete(m.OperatorSession).where(
                m.OperatorSession.token_sha256 == token_digest(previous)
            )
        )
    db.add(
        m.OperatorSession(
            token_sha256=token_digest(token),
            account_id=account.id,
            credential_sha256=account.token_sha256,
            expires_at=now + SESSION_AGE,
        )
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(SESSION_AGE.total_seconds()),
        path="/api",
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
    )
    return session_view(account, token)


@router.get("/session", response_model=SessionView)
def current_session(request: Request, response: Response, actor: Actor):
    response.headers["Cache-Control"] = "no-store"
    return session_view(actor, getattr(request.state, "session_token", None))


@router.post("/logout", status_code=204, dependencies=[AUTHENTICATED])
def logout(request: Request, response: Response, db: Db):
    if token := getattr(request.state, "session_token", None):
        db.execute(
            delete(m.OperatorSession).where(m.OperatorSession.token_sha256 == token_digest(token))
        )
        db.commit()
    response.delete_cookie(
        COOKIE,
        path="/api",
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
    )
