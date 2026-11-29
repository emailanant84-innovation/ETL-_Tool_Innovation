from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update

from etl_workbench import models as m
from etl_workbench.auth import OPERATOR
from etl_workbench.database import Db, lock_scheduler, require
from etl_workbench.pipeline import passing_verification, run_detail, run_status
from etl_workbench.scheduler import (
    Dispatch,
    Schedule,
    active_production,
    check_dependencies,
    dispatch_model,
    get_dispatches,
    in_flight,
    queue_dispatch,
    schedule_model,
)
from etl_workbench.schemas import Input, Record, Timestamp

router = APIRouter(prefix="/api", tags=["Pipeline scheduling"])
Profile = Literal["development", "production"]


class ScheduleWrite(Input):
    release_id: UUID | None = None
    source_batch_id: UUID | None = None
    interval_minutes: int = Field(ge=1, le=10_080)
    priority: int = Field(default=50, ge=0, le=100)
    freshness_minutes: int = Field(default=60, ge=1, le=10_080)
    upstream_feature_ids: list[UUID] = Field(default_factory=list, max_length=25)
    enabled: bool = True

    @field_validator("upstream_feature_ids")
    @classmethod
    def unique_upstreams(cls, upstream_ids: list[UUID]) -> list[UUID]:
        if len(set(upstream_ids)) != len(upstream_ids):
            raise ValueError("Select each upstream feature once.")
        return upstream_ids


class ScheduleView(Record):
    release_id: UUID | None = None
    source_batch_id: UUID | None
    interval_minutes: int
    priority: int
    freshness_minutes: int
    upstream_feature_ids: list[UUID]
    enabled: bool
    next_due_at: Timestamp | None


class ScheduleState(Input):
    enabled: bool


class Publication(BaseModel):
    feature_id: UUID
    run_id: int


class DispatchView(Record):
    release_id: UUID
    deployment_id: int | None
    source_batch_id: UUID | None
    automatic: bool
    due_at: Timestamp
    status: str
    detail: str
    pipeline_run_id: int | None
    upstream_runs: list[Publication]
    can_stop: bool


class ScheduleOverview(BaseModel):
    schedule: ScheduleView | None
    dispatches: list[DispatchView]


def schedule_for(db: Db, feature_id: UUID, production_only: bool) -> Schedule | None:
    model = schedule_model(production_only)
    return db.scalar(select(model).where(model.feature_id == feature_id))


def require_schedule(db: Db, feature_id: UUID, production_only: bool) -> Schedule:
    schedule = schedule_for(db, feature_id, production_only)
    if schedule is None:
        raise HTTPException(404, "Save a schedule for this feature first.")
    return schedule


def dispatch_view(request: Dispatch) -> DispatchView:
    status = run_status(request.run) if request.run else request.state.value
    if request.state == m.DispatchState.REJECTED:
        status = "failed"
    return DispatchView(
        id=request.id,
        release_id=request.release_id,
        deployment_id=request.deployment_id
        if isinstance(request, m.ProductionScheduleDispatch)
        else None,
        source_batch_id=request.source_batch_id,
        automatic=request.automatic,
        due_at=request.due_at,
        status=status,
        detail=run_detail(request.run, status) if request.run else request.detail,
        pipeline_run_id=request.pipeline_run_id,
        upstream_runs=request.upstream_runs,
        can_stop=bool(request.run and request.run.control and status == "running"),
    )


@router.get("/features/{feature_id}/schedule", response_model=ScheduleOverview)
def overview(feature_id: UUID, db: Db, profile: Profile = "development"):
    require(db, m.Feature, feature_id)
    production_only = profile == "production"
    schedule = schedule_for(db, feature_id, production_only)
    return ScheduleOverview(
        schedule=ScheduleView.model_validate(schedule) if schedule else None,
        dispatches=[
            dispatch_view(row)
            for row in get_dispatches(db, schedule.id, production_only=production_only)
        ]
        if schedule
        else [],
    )


def set_schedule_state(db: Db, schedule: Schedule, enabled: bool) -> None:
    production_only = isinstance(schedule, m.ProductionSchedule)
    if enabled and production_only:
        try:
            with db.no_autoflush:
                active_production(db, schedule.feature_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    schedule.enabled = enabled
    if enabled:
        if schedule.next_due_at is None:
            schedule.next_due_at = datetime.now(UTC) + timedelta(minutes=schedule.interval_minutes)
        return
    schedule.next_due_at = None
    model = dispatch_model(production_only)
    db.execute(
        update(model)
        .where(
            model.schedule_id == schedule.id,
            model.state == m.DispatchState.QUEUED,
            model.automatic.is_(True),
        )
        .values(state=m.DispatchState.CANCELLED, detail="Schedule paused.")
    )


@router.put("/features/{feature_id}/schedule", response_model=ScheduleView, dependencies=[OPERATOR])
def save_schedule(
    feature_id: UUID, payload: ScheduleWrite, db: Db, profile: Profile = "development"
):
    lock_scheduler(db)
    require(db, m.Feature, feature_id)
    production_only = profile == "production"
    if production_only:
        if payload.release_id is not None:
            raise HTTPException(422, "Production schedules use the active deployment.")
    else:
        if payload.release_id is None:
            raise HTTPException(422, "Choose a release with passing verification.")
        release = require(db, m.Release, payload.release_id)
        if (
            release.feature_id != feature_id
            or db.scalar(passing_verification().where(m.Release.id == release.id).limit(1)) is None
        ):
            raise HTTPException(
                422, "Choose a release from this feature with passing verification."
            )
    if payload.source_batch_id:
        batch = require(db, m.RawBatch, payload.source_batch_id)
        if batch.feature_id != feature_id:
            raise HTTPException(422, "Choose a source batch from this feature.")
    try:
        check_dependencies(
            db, feature_id, payload.upstream_feature_ids, production_only=production_only
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    schedule = schedule_for(db, feature_id, production_only)
    if schedule is None:
        schedule = schedule_model(production_only)(feature_id=feature_id)
        db.add(schedule)
    if isinstance(schedule, m.PipelineSchedule):
        schedule.release_id = payload.release_id
    if schedule.interval_minutes != payload.interval_minutes:
        schedule.next_due_at = None
    for name, value in payload.model_dump(
        exclude={"upstream_feature_ids", "enabled", "release_id"}
    ).items():
        setattr(schedule, name, value)
    schedule.upstream_feature_ids = [str(item) for item in payload.upstream_feature_ids]
    set_schedule_state(db, schedule, payload.enabled)
    db.commit()
    return schedule


@router.patch(
    "/features/{feature_id}/schedule/state", response_model=ScheduleView, dependencies=[OPERATOR]
)
def change_schedule_state(
    feature_id: UUID, payload: ScheduleState, db: Db, profile: Profile = "development"
):
    lock_scheduler(db)
    schedule = require_schedule(db, feature_id, profile == "production")
    set_schedule_state(db, schedule, payload.enabled)
    db.commit()
    return schedule


@router.post(
    "/features/{feature_id}/schedule/queue",
    status_code=201,
    response_model=DispatchView,
    dependencies=[OPERATOR],
)
def queue_manual(feature_id: UUID, db: Db, profile: Profile = "development"):
    lock_scheduler(db)
    production_only = profile == "production"
    schedule = require_schedule(db, feature_id, production_only)
    now = datetime.now(UTC)
    if in_flight(db, schedule.id, now, production_only=production_only):
        raise HTTPException(409, "This schedule already has a queued or running request.")
    try:
        request = queue_dispatch(db, schedule, now, automatic=False)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return dispatch_view(request)


@router.post(
    "/schedule-dispatches/{dispatch_id}/cancel",
    response_model=DispatchView,
    dependencies=[OPERATOR],
)
def cancel_dispatch(dispatch_id: UUID, db: Db, profile: Profile = "development"):
    lock_scheduler(db)
    request = require(db, dispatch_model(profile == "production"), dispatch_id)
    if request.state != m.DispatchState.QUEUED:
        raise HTTPException(409, "Only queued requests can be cancelled here.")
    request.state = m.DispatchState.CANCELLED
    request.detail = "Cancelled by operator."
    db.commit()
    return dispatch_view(request)
