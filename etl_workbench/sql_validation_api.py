from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, PositiveInt, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from etl_workbench import models as m
from etl_workbench import snapshot_sql
from etl_workbench.auth import VALIDATOR, Actor
from etl_workbench.database import Db
from etl_workbench.query_api import Curated, Landed, SnapshotRef, snapshot_data
from etl_workbench.schemas import Input, Record, RequirementSelection, Timestamp
from etl_workbench.validation import lock_final_review, stage_task, technical_requirements

router = APIRouter(prefix="/api", tags=["SQL validation"])


class CheckCreate(RequirementSelection):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    query_id: UUID
    query_revision: PositiveInt
    expected_count: int = Field(default=0, strict=True, ge=0, lt=2**53)


class CheckView(Record):
    name: str
    query_id: UUID
    query_revision: int
    sql: str
    requirement_ids: list[UUID]
    expected_count: int


class CheckRequest(Input):
    snapshot: SnapshotRef


class EvidenceView(Record):
    check_id: UUID
    snapshot: SnapshotRef
    snapshot_sha256: str
    executed_by: str
    created_at: Timestamp
    outcome: m.RunOutcome
    observed_count: int | None
    detail: str


class ValidationWorkspace(BaseModel):
    checks: list[CheckView]
    evidence: list[EvidenceView]


def check_view(check: m.SqlValidationCheck) -> CheckView:
    return CheckView(
        id=check.id,
        name=check.name,
        query_id=check.query_id,
        query_revision=check.query_revision,
        sql=check.sql,
        requirement_ids=[link.requirement_id for link in check.links],
        expected_count=check.expected_count,
    )


def evidence_view(run: m.SqlValidationRun) -> EvidenceView:
    return EvidenceView(
        id=run.id,
        check_id=run.check_id,
        snapshot=Landed(id=run.batch_id)
        if run.batch_id is not None
        else Curated(id=run.pipeline_run_id),
        snapshot_sha256=run.snapshot_sha256,
        executed_by=run.executor.username,
        created_at=run.created_at,
        outcome=run.outcome,
        observed_count=run.observed_count,
        detail=run.detail,
    )


@router.get("/features/{feature_id}/sql-checks", response_model=ValidationWorkspace)
def list_checks(feature_id: UUID, db: Db):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    checks = db.scalars(
        select(m.SqlValidationCheck)
        .where(m.SqlValidationCheck.task_id == task.id)
        .options(selectinload(m.SqlValidationCheck.links))
        .order_by(m.SqlValidationCheck.created_at.desc(), m.SqlValidationCheck.id.desc())
    )
    evidence = db.scalars(
        select(m.SqlValidationRun)
        .join(m.SqlValidationCheck, m.SqlValidationCheck.id == m.SqlValidationRun.check_id)
        .where(m.SqlValidationCheck.task_id == task.id)
        .options(joinedload(m.SqlValidationRun.executor))
        .order_by(m.SqlValidationRun.created_at.desc(), m.SqlValidationRun.id.desc())
        .limit(50)
    )
    return ValidationWorkspace(
        checks=[check_view(check) for check in checks],
        evidence=[evidence_view(run) for run in evidence],
    )


@router.post(
    "/features/{feature_id}/sql-checks",
    status_code=201,
    response_model=CheckView,
    dependencies=[VALIDATOR],
)
def create_check(feature_id: UUID, payload: CheckCreate, db: Db, actor: Actor):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    query = db.get(m.SavedSnapshotQuery, payload.query_id)
    if query is None or query.feature_id != feature_id:
        raise HTTPException(404, "Saved query not found for this feature.")
    if payload.query_revision != query.revision:
        raise HTTPException(409, "The saved query changed. Reload it before pinning a check.")
    requirements = technical_requirements(db, feature_id, payload.requirement_ids)
    check = m.SqlValidationCheck(
        task_id=task.id,
        query_id=query.id,
        query_revision=query.revision,
        sql=query.sql,
        name=payload.name,
        expected_count=payload.expected_count,
        created_by=actor.id,
        links=[m.SqlValidationRequirement(requirement_id=item) for item in requirements],
    )
    lock_final_review(db, task.epic_id, invalidate=True)
    db.add(check)
    db.commit()
    return check_view(check)


def assert_count(
    result: snapshot_sql.Result, expected: int
) -> tuple[m.RunOutcome, int | None, str]:
    if result.truncated or len(result.columns) != 1 or len(result.rows) != 1:
        return m.RunOutcome.BLOCKED, None, "Return exactly one row with one integer count."
    observed = result.rows[0][0]
    if type(observed) is not int or observed < 0:
        return m.RunOutcome.BLOCKED, None, "Return a nonnegative integer count."
    outcome = m.RunOutcome.PASSED if observed == expected else m.RunOutcome.FAILED
    return outcome, observed, f"Expected {expected:,}. Observed {observed:,}."


@router.post(
    "/features/{feature_id}/sql-checks/{check_id}/runs",
    status_code=201,
    response_model=EvidenceView,
    dependencies=[VALIDATOR],
)
def run_check(feature_id: UUID, check_id: UUID, payload: CheckRequest, db: Db, actor: Actor):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    check = db.get(m.SqlValidationCheck, check_id)
    if check is None or check.task_id != task.id:
        raise HTTPException(404, "SQL check not found for this feature.")
    executor, sql, expected, epic_id = actor.id, check.sql, check.expected_count, task.epic_id
    try:
        info, columns, rows = snapshot_data(db, feature_id, payload.snapshot)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    try:
        outcome, observed, detail = assert_count(snapshot_sql.execute(sql, columns, rows), expected)
    except snapshot_sql.QueryError as exc:
        outcome, observed, detail = m.RunOutcome.BLOCKED, None, str(exc)[:240]
    lock_final_review(db, epic_id, invalidate=True)
    ref = payload.snapshot
    run = m.SqlValidationRun(
        check_id=check_id,
        batch_id=ref.id if isinstance(ref, Landed) else None,
        pipeline_run_id=ref.id if isinstance(ref, Curated) else None,
        snapshot_sha256=info.sha256,
        executed_by=executor,
        outcome=outcome,
        observed_count=observed,
        detail=detail,
        created_at=datetime.now(UTC),
    )
    db.add(run)
    db.commit()
    return evidence_view(run)
