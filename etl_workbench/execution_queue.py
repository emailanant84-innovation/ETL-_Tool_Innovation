"""Persist and process requests to verify releases and execute landed batches."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, select, update
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench import pipeline, production, verify_release
from etl_workbench.database import lock_scheduler
from etl_workbench.git_source import GitSource
from etl_workbench.schemas import as_utc

ACTIVE = (m.ExecutionState.QUEUED, m.ExecutionState.RUNNING)
EXPIRED = "The worker did not finish within the execution window. Submit a new request to retry."


class ExecutionConflict(ValueError):
    pass


class ExecutionExpired(RuntimeError):
    pass


def request_state(request: m.ExecutionRequest | m.ScriptExecution) -> m.ExecutionState:
    if (
        request.state == m.ExecutionState.RUNNING
        and datetime.now(UTC) >= as_utc(request.started_at) + pipeline.RUN_WINDOW
    ):
        return m.ExecutionState.INTERRUPTED
    return request.state


def execution_profile(production_only: bool):
    deployment = m.ExecutionRequest.deployment_id
    return deployment.is_not(None) if production_only else deployment.is_(None)


def expire_running(db: Session, now: datetime, production_only: bool) -> None:
    db.execute(
        update(m.ExecutionRequest)
        .where(
            execution_profile(production_only),
            m.ExecutionRequest.state == m.ExecutionState.RUNNING,
            m.ExecutionRequest.started_at <= now - pipeline.RUN_WINDOW,
        )
        .values(state=m.ExecutionState.INTERRUPTED, detail=EXPIRED, finished_at=now)
    )


def enqueue(
    db: Session,
    release: m.Release,
    batch: m.RawBatch | None,
    requested_by: UUID,
    *,
    deployment: m.ProductionDeployment | None = None,
) -> tuple[m.ExecutionRequest, bool]:
    if batch is None:
        if deployment is not None:
            raise ValueError("Production requests require a source batch.")
        verify_release.approved_manifest(release)
    else:
        pipeline.verified_batch_manifest(
            db, release, batch, verification_id=deployment.verification_id if deployment else None
        )
    lock_scheduler(db)
    if deployment is not None:
        production.require_active(db, deployment, release)
    now = datetime.now(UTC)
    expire_running(db, now, deployment is not None)
    batch_id = batch.id if batch is not None else None
    deployment_id = deployment.id if deployment else None
    existing = db.scalar(
        select(m.ExecutionRequest).where(
            m.ExecutionRequest.release_id == release.id,
            m.ExecutionRequest.batch_id == batch_id,
            m.ExecutionRequest.deployment_id == deployment_id,
            m.ExecutionRequest.state.in_(ACTIVE),
        )
    )
    request = existing or m.ExecutionRequest(
        release_id=release.id,
        batch_id=batch_id,
        deployment_id=deployment_id,
        requested_by=requested_by,
        state=m.ExecutionState.QUEUED,
        created_at=now,
        detail="Waiting for an execution worker.",
    )
    if existing is None:
        db.add(request)
    db.commit()
    return request, existing is None


def cancel(db: Session, request_id: UUID) -> m.ExecutionRequest:
    lock_scheduler(db)
    changed = db.execute(
        update(m.ExecutionRequest)
        .where(
            m.ExecutionRequest.id == request_id, m.ExecutionRequest.state == m.ExecutionState.QUEUED
        )
        .values(
            state=m.ExecutionState.CANCELLED,
            detail="The request was cancelled before execution.",
            finished_at=datetime.now(UTC),
        )
    )
    if not changed.rowcount:
        raise ExecutionConflict("Only queued requests can be cancelled.")
    db.commit()
    return db.get(m.ExecutionRequest, request_id)


def finish(
    db: Session,
    request_id: UUID,
    state: m.ExecutionState,
    detail: str,
    *,
    check_id: UUID | None = None,
) -> None:
    """Commit the result and request together, provided the claim is still current."""
    now = datetime.now(UTC)
    claimed = (
        m.ExecutionRequest.state.in_((m.ExecutionState.RUNNING, m.ExecutionState.INTERRUPTED))
        if state == m.ExecutionState.CANCELLED
        else and_(
            m.ExecutionRequest.state == m.ExecutionState.RUNNING,
            m.ExecutionRequest.started_at > now - pipeline.RUN_WINDOW,
        )
    )
    changed = db.execute(
        update(m.ExecutionRequest)
        .where(
            m.ExecutionRequest.id == request_id,
            claimed,
        )
        .values(state=state, detail=detail[:200], finished_at=now, release_check_id=check_id)
    )
    if not changed.rowcount:
        raise ExecutionExpired(EXPIRED)


def process_next(
    db: Session, git: GitSource, *, production_only: bool = False
) -> m.ExecutionRequest | None:
    lock_scheduler(db)
    now = datetime.now(UTC)
    expire_running(db, now, production_only)
    request = db.scalar(
        select(m.ExecutionRequest)
        .where(
            m.ExecutionRequest.state == m.ExecutionState.QUEUED, execution_profile(production_only)
        )
        .order_by(m.ExecutionRequest.created_at, m.ExecutionRequest.id)
        .limit(1)
    )
    if request is None:
        db.commit()
        return None

    request_id = request.id
    release = request.release
    batch = request.batch
    run, manifest = None, None
    try:
        deployment = request.deployment
        if deployment is not None:
            if batch is None:
                raise ValueError("Production requests require a source batch.")
            production.require_active(db, deployment, release)
        if batch is None:
            verify_release.approved_manifest(release)
        else:
            run, manifest = pipeline.stage_run(db, release, batch, deployment=deployment)
    except (verify_release.VerificationError, ValueError) as exc:
        request.state = m.ExecutionState.FAILED
        request.detail = str(exc)[:200]
        request.finished_at = datetime.now(UTC)
        db.commit()
        return request

    if run is not None:
        db.flush()
        request.pipeline_run_id = run.id
    request.state = m.ExecutionState.RUNNING
    request.started_at = now
    request.detail = "Running PySpark."
    db.commit()

    def record_check(check: m.ReleaseCheck) -> None:
        state = (
            m.ExecutionState.SUCCEEDED
            if check.outcome == m.VerificationOutcome.PASSED
            else m.ExecutionState.FAILED
        )
        finish(db, request_id, state, check.detail, check_id=check.id)

    def record_run(result: m.PipelineRun) -> None:
        if pipeline.run_status(result) == "stopped":
            state = m.ExecutionState.CANCELLED
        elif result.status == m.PipelineStatus.SUCCEEDED:
            state = m.ExecutionState.SUCCEEDED
        else:
            state = m.ExecutionState.FAILED
        finish(db, request_id, state, result.detail)

    try:
        if run is None:
            verify_release.verify(db, release, git, on_result=record_check)
        else:
            pipeline.execute_run(db, run, manifest, git, on_result=record_run)
    except ExecutionExpired:
        db.rollback()
        expire_running(db, datetime.now(UTC), production_only)
        db.commit()
    except KeyboardInterrupt:
        db.rollback()
        try:
            finish(db, request_id, m.ExecutionState.INTERRUPTED, "The worker was stopped.")
        except ExecutionExpired:
            expire_running(db, datetime.now(UTC), production_only)
        db.commit()
        raise
    except verify_release.VerificationError as exc:
        # An approval can change between staging a verification and reading its manifest.
        db.rollback()
        try:
            finish(db, request_id, m.ExecutionState.FAILED, str(exc))
        except ExecutionExpired:
            expire_running(db, datetime.now(UTC), production_only)
        db.commit()
    return request
