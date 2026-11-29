"""Dispatch eligible scheduled batches through their assigned worker profile."""

import argparse
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload

from etl_workbench import models as m
from etl_workbench import pipeline, production
from etl_workbench.database import build_engine, database_url, lock_scheduler
from etl_workbench.git_source import GitSource, configured_git_source
from etl_workbench.schemas import as_utc
from etl_workbench.verify_release import VerificationError

Schedule = m.PipelineSchedule | m.ProductionSchedule
Dispatch = m.ScheduleDispatch | m.ProductionScheduleDispatch


def schedule_model(production_only: bool):
    return m.ProductionSchedule if production_only else m.PipelineSchedule


def dispatch_model(production_only: bool):
    return m.ProductionScheduleDispatch if production_only else m.ScheduleDispatch


def active_production(db: Session, feature_id: UUID) -> m.ProductionDeployment:
    deployment = production.active_deployment(db, feature_id)
    if deployment is None:
        raise ValueError("Activate a production deployment first.")
    return deployment


def check_dependencies(
    db: Session, feature_id: UUID, upstream_ids: list[UUID], *, production_only: bool = False
) -> None:
    existing = set(db.scalars(select(m.Feature.id).where(m.Feature.id.in_(upstream_ids))))
    if existing != set(upstream_ids):
        raise ValueError("Select existing upstream features.")
    graph = {
        str(row.feature_id): row.upstream_feature_ids
        for row in db.scalars(select(schedule_model(production_only)))
    }
    pending = [str(item) for item in upstream_ids]
    visited = set()
    while pending:
        item = pending.pop()
        if item == str(feature_id):
            raise ValueError("These dependencies create a cycle.")
        if item not in visited:
            visited.add(item)
            pending.extend(graph.get(item, ()))


def in_flight(
    db: Session, schedule_id: UUID, now: datetime, *, production_only: bool = False
) -> bool:
    model = dispatch_model(production_only)
    return (
        db.scalar(
            select(model.id)
            .outerjoin(model.run)
            .where(
                model.schedule_id == schedule_id,
                or_(
                    model.state == m.DispatchState.QUEUED,
                    and_(
                        m.PipelineRun.status == m.PipelineStatus.RUNNING,
                        m.PipelineRun.started_at > now - pipeline.RUN_WINDOW,
                    ),
                ),
            )
            .limit(1)
        )
        is not None
    )


def queue_dispatch(
    db: Session,
    schedule: Schedule,
    due_at: datetime,
    *,
    automatic: bool,
) -> Dispatch:
    fields = dict(
        schedule_id=schedule.id,
        automatic=automatic,
        due_at=due_at,
        source_batch_id=schedule.source_batch_id,
        priority=schedule.priority,
        upstream_feature_ids=schedule.upstream_feature_ids,
        freshness_minutes=schedule.freshness_minutes,
        state=m.DispatchState.QUEUED,
        detail="Waiting for the scheduler.",
    )
    if isinstance(schedule, m.ProductionSchedule):
        deployment = active_production(db, schedule.feature_id)
        dispatch = m.ProductionScheduleDispatch(deployment_id=deployment.id, **fields)
    else:
        dispatch = m.ScheduleDispatch(release_id=schedule.release_id, **fields)
    db.add(dispatch)
    return dispatch


def enqueue_due(db: Session, now: datetime, *, production_only: bool = False) -> None:
    model = schedule_model(production_only)
    schedules = db.scalars(
        select(model).where(model.enabled.is_(True), model.next_due_at <= now)
    ).all()
    for schedule in schedules:
        if in_flight(db, schedule.id, now, production_only=production_only):
            continue
        due = as_utc(schedule.next_due_at)
        try:
            queue_dispatch(db, schedule, due, automatic=True)
        except ValueError:
            # Leave a due slot pending if no production deployment is available.
            continue
        interval = timedelta(minutes=schedule.interval_minutes)
        schedule.next_due_at = due + ((now - due) // interval + 1) * interval


def upstream_publications(
    db: Session,
    dispatch: Dispatch,
    now: datetime,
) -> tuple[list[dict], str | None]:
    selected = []
    cutoff = now - timedelta(minutes=dispatch.freshness_minutes)
    production_only = isinstance(dispatch, m.ProductionScheduleDispatch)
    for feature_id in dispatch.upstream_feature_ids:
        feature_uuid = UUID(feature_id)
        query = (
            select(m.PipelineRun)
            .join(m.PipelineRun.batch)
            .where(
                m.RawBatch.feature_id == feature_uuid,
                m.PipelineRun.status == m.PipelineStatus.SUCCEEDED,
            )
            .order_by(m.PipelineRun.id.desc())
            .limit(1)
        )
        if production_only:
            deployment = production.active_deployment(db, feature_uuid)
            published = (
                db.scalar(query.where(m.PipelineRun.deployment_id == deployment.id))
                if deployment
                else None
            )
        else:
            published = db.scalar(query.where(m.PipelineRun.deployment_id.is_(None)))
        if published is None or as_utc(published.finished_at) < cutoff:
            feature = db.get(m.Feature, feature_uuid)
            publication = "production publication" if production_only else "publication"
            return [], f"Waiting for a recent {publication} from {feature.title}."[:200]
        selected.append({"feature_id": feature_id, "run_id": published.id})
    return selected, None


def dispatch_next(
    db: Session, git: GitSource, now: datetime | None = None, *, production_only: bool = False
) -> int | None:
    """Claim one ready request and return its completed pipeline run ID."""
    lock_scheduler(db)
    now = now or datetime.now(UTC)
    enqueue_due(db, now, production_only=production_only)
    dispatch_table = dispatch_model(production_only)
    schedule_table = schedule_model(production_only)
    choices = db.execute(
        select(dispatch_table, schedule_table.feature_id)
        .join(schedule_table, schedule_table.id == dispatch_table.schedule_id)
        .where(dispatch_table.state == m.DispatchState.QUEUED)
        .order_by(dispatch_table.priority.desc(), dispatch_table.due_at, dispatch_table.id)
    ).all()
    for dispatch, feature_id in choices:
        deployment = (
            dispatch.deployment if isinstance(dispatch, m.ProductionScheduleDispatch) else None
        )
        try:
            if deployment is not None:
                production.require_active(db, deployment, deployment.release)
            batch = (
                db.get(m.RawBatch, dispatch.source_batch_id)
                if dispatch.source_batch_id
                else db.scalar(
                    select(m.RawBatch)
                    .where(m.RawBatch.feature_id == feature_id)
                    .order_by(m.RawBatch.created_at.desc(), m.RawBatch.id.desc())
                    .limit(1)
                )
            )
            if batch is None:
                dispatch.detail = "Waiting for a landed CSV batch."
                continue
            upstream, blocked = upstream_publications(db, dispatch, now)
            if blocked:
                dispatch.detail = blocked
                continue
            release = deployment.release if deployment else db.get(m.Release, dispatch.release_id)
            run, manifest = pipeline.stage_run(db, release, batch, deployment=deployment)
        except (VerificationError, ValueError) as exc:
            dispatch.state = m.DispatchState.REJECTED
            dispatch.detail = str(exc)[:200]
            continue
        db.flush()
        dispatch.pipeline_run_id = run.id
        dispatch.state = m.DispatchState.DISPATCHED
        dispatch.upstream_runs = upstream
        dispatch.detail = ""
        db.commit()
        return pipeline.execute_run(db, run, manifest, git).id

    db.commit()
    return None


def get_dispatches(db: Session, schedule_id: UUID, *, production_only: bool = False):
    model = dispatch_model(production_only)
    query = (
        select(model)
        .where(model.schedule_id == schedule_id)
        .options(joinedload(model.run).joinedload(m.PipelineRun.control))
        .order_by(model.due_at.desc(), model.id)
    )
    if production_only:
        query = query.options(joinedload(m.ProductionScheduleDispatch.deployment))
    return db.scalars(query).all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once", action="store_true", help="Check the queue and launch at most one run."
    )
    args = parser.parse_args()
    engine = build_engine(database_url())
    git = configured_git_source()
    try:
        while True:
            failure = False
            with Session(engine) as db:
                run_id = dispatch_next(db, git)
                if run_id is not None:
                    run = db.get(m.PipelineRun, run_id)
                    failure = run.status != m.PipelineStatus.SUCCEEDED
                    print(f"Run #{run_id} {pipeline.run_status(run)}: {run.detail}", flush=True)
            if args.once:
                return int(failure)
            if run_id is None:
                time.sleep(5)
    except KeyboardInterrupt:
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
