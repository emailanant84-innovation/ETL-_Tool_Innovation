from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import contains_eager, joinedload

from etl_workbench import execution_queue, pipeline
from etl_workbench import models as m
from etl_workbench.auth import OPERATOR, VALIDATOR, Actor, check_role
from etl_workbench.database import Db, require
from etl_workbench.review_git import DeliveryConflict
from etl_workbench.schemas import Input, Record, Timestamp
from etl_workbench.verify_release import VerificationError

router = APIRouter(prefix="/api", tags=["Execution queue"])


class BatchRequest(Input):
    release_id: UUID
    batch_id: UUID


class RequestView(Record):
    release_id: UUID
    version: str
    batch_id: UUID | None
    deployment_id: int | None
    filename: str | None
    requested_by: str
    state: m.ExecutionState
    detail: str
    created_at: Timestamp
    started_at: Timestamp | None
    finished_at: Timestamp | None
    release_check_id: UUID | None
    pipeline_run_id: int | None
    stopping: bool


def request_view(request: m.ExecutionRequest) -> RequestView:
    state = execution_queue.request_state(request)
    stopping = (
        state == m.ExecutionState.RUNNING
        and request.run is not None
        and pipeline.run_status(request.run) == "stopping"
    )
    detail = request.detail if state == request.state else execution_queue.EXPIRED
    return RequestView(
        id=request.id,
        release_id=request.release_id,
        version=request.release.version,
        batch_id=request.batch_id,
        deployment_id=request.deployment_id,
        filename=request.batch.filename if request.batch else None,
        requested_by=request.requester.username,
        state=state,
        detail=pipeline.STOPPING if stopping else detail,
        created_at=request.created_at,
        started_at=request.started_at,
        finished_at=request.finished_at,
        release_check_id=request.release_check_id,
        pipeline_run_id=request.pipeline_run_id,
        stopping=stopping,
    )


@router.get("/features/{feature_id}/execution-requests", response_model=list[RequestView])
def list_requests(feature_id: UUID, kind: Literal["verification", "batch", "production"], db: Db):
    require(db, m.Feature, feature_id)
    batch = m.ExecutionRequest.batch_id
    items = db.scalars(
        select(m.ExecutionRequest)
        .join(m.ExecutionRequest.release)
        .where(
            m.Release.feature_id == feature_id,
            execution_queue.execution_profile(kind == "production"),
            batch.is_(None) if kind == "verification" else batch.is_not(None),
        )
        .options(
            contains_eager(m.ExecutionRequest.release),
            joinedload(m.ExecutionRequest.requester),
            joinedload(m.ExecutionRequest.batch),
            joinedload(m.ExecutionRequest.run).joinedload(m.PipelineRun.control),
        )
        .order_by(
            m.ExecutionRequest.state.in_(execution_queue.ACTIVE).desc(),
            m.ExecutionRequest.created_at.desc(),
            m.ExecutionRequest.id,
        )
        .limit(100)
    )
    return [request_view(item) for item in items]


def submit(
    db: Db,
    release: m.Release,
    batch: m.RawBatch | None,
    actor: Actor,
    response: Response,
    *,
    deployment: m.ProductionDeployment | None = None,
):
    try:
        request, created = execution_queue.enqueue(
            db, release, batch, actor.id, deployment=deployment
        )
    except DeliveryConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (VerificationError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    if not created:
        response.status_code = 200
    return request_view(request)


@router.post(
    "/releases/{release_id}/verification-requests",
    status_code=202,
    response_model=RequestView,
    dependencies=[VALIDATOR],
)
def request_verification(release_id: UUID, db: Db, actor: Actor, response: Response):
    return submit(db, require(db, m.Release, release_id), None, actor, response)


@router.post(
    "/features/{feature_id}/pipeline/requests",
    status_code=202,
    response_model=RequestView,
    dependencies=[OPERATOR],
)
def request_batch(
    feature_id: UUID, payload: BatchRequest, db: Db, actor: Actor, response: Response
):
    release = require(db, m.Release, payload.release_id)
    batch = require(db, m.RawBatch, payload.batch_id)
    if release.feature_id != feature_id or batch.feature_id != feature_id:
        raise HTTPException(422, "Choose a batch and a release that belong to this feature.")
    return submit(db, release, batch, actor, response)


@router.post("/execution-requests/{request_id}/cancel", response_model=RequestView)
def cancel_request(request_id: UUID, db: Db, actor: Actor):
    request = require(db, m.ExecutionRequest, request_id)
    check_role(
        actor, m.OperatorRole.VALIDATOR if request.batch_id is None else m.OperatorRole.OPERATOR
    )
    try:
        return request_view(execution_queue.cancel(db, request_id))
    except execution_queue.ExecutionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
