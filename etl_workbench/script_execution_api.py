from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import contains_eager, joinedload

from etl_workbench import models as m
from etl_workbench import script_execution
from etl_workbench.auth import APPROVER, VALIDATOR, Actor
from etl_workbench.database import Db, lock_scheduler, require
from etl_workbench.execution_queue import EXPIRED, ExecutionConflict, request_state
from etl_workbench.query_api import Curated, Landed, SnapshotRef, snapshot_record
from etl_workbench.schemas import Input, Record, Timestamp
from etl_workbench.validation import stage_task
from etl_workbench.verify_release import VerificationError

router = APIRouter(prefix="/api", tags=["Script execution"])
PAGE_SIZE = 50


class RunRequest(Input):
    snapshot: SnapshotRef


class ExecutionView(Record):
    script_id: UUID
    script_title: str
    runtime: m.ScriptRuntime
    commit_sha: str
    path: str
    source_sha256: str
    image_id: str
    snapshot: SnapshotRef
    snapshot_sha256: str
    requested_by: str
    state: m.ExecutionState
    outcome: m.RunOutcome | None
    detail: str
    created_at: Timestamp
    started_at: Timestamp | None
    finished_at: Timestamp | None


class ExecutionPage(BaseModel):
    items: list[ExecutionView]
    next_offset: int | None


def request_view(request: m.ScriptExecution) -> ExecutionView:
    program = request.program
    state = request_state(request)
    return ExecutionView(
        id=request.id,
        script_id=request.script_id,
        script_title=program.script.title,
        runtime=program.runtime,
        commit_sha=program.commit_sha,
        path=program.path,
        source_sha256=program.source_sha256,
        image_id=program.image_id,
        snapshot=Landed(id=request.batch_id)
        if request.batch_id is not None
        else Curated(id=request.pipeline_run_id),
        snapshot_sha256=request.snapshot_sha256,
        requested_by=request.requester.username,
        state=state,
        outcome=request.outcome,
        detail=request.detail if state == request.state else EXPIRED,
        created_at=request.created_at,
        started_at=request.started_at,
        finished_at=request.finished_at,
    )


@router.post("/scripts/{script_id}/approve", status_code=204, dependencies=[APPROVER])
def approve(script_id: UUID, db: Db, actor: Actor):
    actor_id = actor.id
    lock_scheduler(db)
    program = require(db, m.ScriptProgram, script_id)
    if program.submitted_by == actor_id:
        raise HTTPException(409, "A different operator must approve this script.")
    if program.approved_at is None:
        program.approved_by = actor_id
        program.approved_at = datetime.now(UTC)
    db.commit()


@router.post(
    "/features/{feature_id}/scripts/{script_id}/executions",
    status_code=202,
    response_model=ExecutionView,
    dependencies=[VALIDATOR],
)
def queue_run(
    feature_id: UUID, script_id: UUID, payload: RunRequest, db: Db, actor: Actor, response: Response
):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    program = db.get(m.ScriptProgram, script_id)
    if program is None or program.script.task_id != task.id:
        raise HTTPException(404, "Committed validation script not found for this feature.")
    snapshot = snapshot_record(db, feature_id, payload.snapshot)
    try:
        request, created = script_execution.enqueue(db, program, snapshot, actor.id)
    except ExecutionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except VerificationError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not created:
        response.status_code = 200
    return request_view(request)


@router.post(
    "/script-executions/{request_id}/cancel",
    response_model=ExecutionView,
    dependencies=[VALIDATOR],
)
def cancel_run(request_id: UUID, db: Db):
    request = require(db, m.ScriptExecution, request_id)
    try:
        script_execution.cancel(db, request)
    except ExecutionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return request_view(request)


@router.get("/features/{feature_id}/script-executions", response_model=ExecutionPage)
def list_runs(feature_id: UUID, db: Db, offset: Annotated[int, Query(ge=0)] = 0):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    runs = db.scalars(
        select(m.ScriptExecution)
        .join(m.ScriptExecution.program)
        .join(m.ScriptProgram.script)
        .where(m.TestScript.task_id == task.id)
        .options(
            contains_eager(m.ScriptExecution.program).contains_eager(m.ScriptProgram.script),
            joinedload(m.ScriptExecution.requester),
        )
        .order_by(m.ScriptExecution.created_at.desc(), m.ScriptExecution.id.desc())
        .offset(offset)
        .limit(PAGE_SIZE + 1)
    ).all()
    return ExecutionPage(
        items=[request_view(run) for run in runs[:PAGE_SIZE]],
        next_offset=offset + PAGE_SIZE if len(runs) > PAGE_SIZE else None,
    )
