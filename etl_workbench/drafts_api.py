from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints, field_validator
from sqlalchemy import select

from etl_workbench import models as m
from etl_workbench.auth import AUTHOR, Actor
from etl_workbench.database import Db, require
from etl_workbench.draft_git import (
    TEMPLATE,
    DraftConflict,
    DraftGit,
    configured_draft_git,
    draft_branch,
)
from etl_workbench.git_source import MAX_BLOB_BYTES, GitUnavailable
from etl_workbench.releases import source_error
from etl_workbench.schemas import GitCommit, GitPath, Input, Record, Timestamp

router = APIRouter(prefix="/api", tags=["Python code drafts"])
Repository = Annotated[DraftGit, Depends(configured_draft_git)]
DraftTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class DraftCreate(Input):
    title: DraftTitle
    job_path: GitPath
    base_commit: GitCommit | None = None
    new_file: bool = False


class DraftCommit(Input):
    expected_head: GitCommit
    source: Annotated[str, StringConstraints(max_length=MAX_BLOB_BYTES)]
    message: DraftTitle

    @field_validator("message")
    @classmethod
    def single_line(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Enter a single-line commit message.")
        return value


class DraftSummary(Record):
    feature_id: UUID
    title: str
    job_path: str
    base_commit: str
    created_at: Timestamp


class Revision(BaseModel):
    commit: str
    author: str
    date: Timestamp
    message: str


class DraftView(DraftSummary):
    branch: str
    creator: str
    head: str
    file_exists: bool
    source: str
    history: list[Revision]


class DraftDiff(BaseModel):
    content: str
    truncated: bool


def snapshot(repo: DraftGit, draft: m.CodeDraft, head: str | None = None) -> DraftView:
    try:
        head = head or repo.branch_tip(draft.id) or draft.base_commit
        data = repo.read_python(head, draft.job_path)
        history = [
            Revision(commit=commit, author=author, date=date, message=message)
            for commit, author, date, message in repo.history(draft.base_commit, head)
        ]
    except (GitUnavailable, ValueError) as exc:
        raise source_error(exc) from exc
    return DraftView(
        **DraftSummary.model_validate(draft).model_dump(),
        branch=draft_branch(draft.id),
        creator=draft.creator.username,
        head=head,
        file_exists=data is not None,
        source=data if data is not None else TEMPLATE,
        history=history,
    )


@router.get("/features/{feature_id}/code-drafts", response_model=list[DraftSummary])
def list_drafts(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    return db.scalars(
        select(m.CodeDraft)
        .where(m.CodeDraft.feature_id == feature_id)
        .order_by(m.CodeDraft.created_at.desc(), m.CodeDraft.id)
    ).all()


@router.post(
    "/features/{feature_id}/code-drafts",
    status_code=201,
    response_model=DraftView,
    dependencies=[AUTHOR],
)
def create_draft(feature_id: UUID, payload: DraftCreate, db: Db, repo: Repository, actor: Actor):
    require(db, m.Feature, feature_id)
    try:
        base = payload.base_commit or repo.default_commit()
        repo.validate_target(base, payload.job_path, payload.new_file)
    except (GitUnavailable, ValueError) as exc:
        raise source_error(exc) from exc
    draft = m.CodeDraft(
        feature_id=feature_id,
        title=payload.title,
        job_path=payload.job_path,
        base_commit=base,
        created_by=actor.id,
    )
    db.add(draft)
    db.flush()
    result = snapshot(repo, draft, base)
    db.commit()
    return result


@router.get("/code-drafts/{draft_id}", response_model=DraftView)
def get_draft(draft_id: UUID, db: Db, repo: Repository):
    return snapshot(repo, require(db, m.CodeDraft, draft_id))


@router.get("/code-drafts/{draft_id}/diff", response_model=DraftDiff)
def read_diff(
    draft_id: UUID,
    db: Db,
    repo: Repository,
    commit: GitCommit | None = None,
    from_base: bool = False,
):
    draft = require(db, m.CodeDraft, draft_id)
    try:
        head = repo.branch_tip(draft.id) or draft.base_commit
        if (
            commit
            and not (from_base and commit == draft.base_commit)
            and commit not in {revision[0] for revision in repo.history(draft.base_commit, head)}
        ):
            raise ValueError("Choose a commit from this draft history.")
        end = commit or head
        start = draft.base_commit if from_base or commit is None else commit + "^"
        content, truncated = repo.diff(start, end, draft.job_path)
    except (GitUnavailable, ValueError) as exc:
        raise source_error(exc) from exc
    return DraftDiff(content=content, truncated=truncated)


@router.post(
    "/code-drafts/{draft_id}/commits",
    status_code=201,
    response_model=DraftView,
    dependencies=[AUTHOR],
)
def commit_draft(draft_id: UUID, payload: DraftCommit, db: Db, repo: Repository, actor: Actor):
    draft = require(db, m.CodeDraft, draft_id)
    try:
        commit = repo.commit(
            draft.id,
            draft.base_commit,
            payload.expected_head,
            draft.job_path,
            payload.source,
            payload.message,
            actor.username,
        )
    except DraftConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (GitUnavailable, ValueError) as exc:
        raise source_error(exc) from exc
    return snapshot(repo, draft, commit)
