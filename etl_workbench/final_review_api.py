from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import defer, joinedload

from etl_workbench import models as m
from etl_workbench.auth import VALIDATOR, Actor
from etl_workbench.database import Db
from etl_workbench.final_review import Readiness, ReviewEvidence, collect_evidence, readiness
from etl_workbench.schemas import Digest, Input, Record, Timestamp
from etl_workbench.validation import lock_final_review, stage_task

router = APIRouter(prefix="/api/features/{feature_id}/final-review", tags=["Final review"])
ReviewState = Literal["pending", "ready", "signed_off", "review_required", "legacy"]


class SignoffRequest(Input):
    evidence_sha256: Digest
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class SignoffView(Record):
    reviewed_by: str
    created_at: Timestamp
    evidence_sha256: str
    note: str


class SignoffDetail(SignoffView):
    evidence: ReviewEvidence


class ReviewWorkspace(BaseModel):
    state: ReviewState
    evidence_sha256: str
    evidence: ReviewEvidence
    readiness: Readiness
    signoffs: list[SignoffView]


def signoffs(task: m.ValidationTask, db: Db, limit: int) -> list[m.FinalReviewSignoff]:
    return list(
        db.scalars(
            select(m.FinalReviewSignoff)
            .options(
                defer(m.FinalReviewSignoff.evidence), joinedload(m.FinalReviewSignoff.reviewer)
            )
            .where(m.FinalReviewSignoff.task_id == task.id)
            .order_by(m.FinalReviewSignoff.created_at.desc(), m.FinalReviewSignoff.id.desc())
            .limit(limit)
        )
    )


def signoff_view(signoff: m.FinalReviewSignoff) -> SignoffView:
    return SignoffView(
        id=signoff.id,
        reviewed_by=signoff.reviewer.username,
        created_at=signoff.created_at,
        evidence_sha256=signoff.evidence_sha256,
        note=signoff.note,
    )


def review_state(
    task_status: m.TaskStatus, last: m.FinalReviewSignoff | None, digest: str, ready: bool
) -> ReviewState:
    if task_status == m.TaskStatus.COMPLETE:
        if last is None:
            return "legacy"
        if last.evidence_sha256 == digest and ready:
            return "signed_off"
    if last is not None:
        return "review_required"
    return "ready" if ready else "pending"


@router.get("", response_model=ReviewWorkspace)
def get_review(feature_id: UUID, db: Db):
    task = stage_task(db, feature_id, m.ValidationStage.FINAL_REVIEW)
    evidence = collect_evidence(db, feature_id)
    digest = evidence.fingerprint()
    current = readiness(evidence)
    history = signoffs(task, db, limit=20)
    state = review_state(task.status, history[0] if history else None, digest, current.ready)
    return ReviewWorkspace(
        state=state,
        evidence_sha256=digest,
        evidence=evidence,
        readiness=current,
        signoffs=[signoff_view(item) for item in history],
    )


@router.post("/signoffs", status_code=201, response_model=SignoffView, dependencies=[VALIDATOR])
def sign_off(feature_id: UUID, payload: SignoffRequest, db: Db, actor: Actor, response: Response):
    task = stage_task(db, feature_id, m.ValidationStage.FINAL_REVIEW)
    lock_final_review(db, task.epic_id)
    db.refresh(task)
    evidence = collect_evidence(db, feature_id)
    digest = evidence.fingerprint()
    if digest != payload.evidence_sha256:
        raise HTTPException(409, "Validation evidence changed. Review the current results first.")
    if not readiness(evidence).ready:
        raise HTTPException(409, "Resolve the Final Review blockers before signing off.")
    history = signoffs(task, db, limit=1)
    if history and task.status == m.TaskStatus.COMPLETE and history[0].evidence_sha256 == digest:
        response.status_code = 200
        return signoff_view(history[0])
    record = m.FinalReviewSignoff(
        task_id=task.id,
        reviewed_by=actor.id,
        evidence=evidence.model_dump(mode="json"),
        evidence_sha256=digest,
        note=payload.note,
        created_at=datetime.now(UTC),
    )
    db.add(record)
    task.status = m.TaskStatus.COMPLETE
    db.commit()
    return signoff_view(record)


@router.get("/signoffs/{signoff_id}", response_model=SignoffDetail)
def get_signoff(feature_id: UUID, signoff_id: UUID, db: Db):
    task = stage_task(db, feature_id, m.ValidationStage.FINAL_REVIEW)
    record = db.scalar(
        select(m.FinalReviewSignoff).where(
            m.FinalReviewSignoff.task_id == task.id, m.FinalReviewSignoff.id == signoff_id
        )
    )
    if record is None:
        raise HTTPException(404, "Sign-off not found for this feature.")
    return SignoffDetail(**signoff_view(record).model_dump(), evidence=record.evidence)
