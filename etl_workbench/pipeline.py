"""Run an approved and verified PySpark release against a landed development batch."""

import argparse
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench import verify_release
from etl_workbench.database import build_engine, database_url
from etl_workbench.git_source import GitSource, GitUnavailable, configured_git_source, sha256
from etl_workbench.mapping_engine import parse_csv, prepare_input
from etl_workbench.quality_engine import RuleResult, blocking_failures, evaluate_quality
from etl_workbench.release_contract import fingerprint_rows
from etl_workbench.schemas import ReleaseManifest, as_utc

RUN_WINDOW = timedelta(seconds=verify_release.TIMEOUT_SECONDS + 45)
STOPPING = "Stop requested. Waiting for the worker to stop this run."
STOPPED = "Stopped by an operator before publication."


class StopRequested(RuntimeError):
    pass


class StopConflict(ValueError):
    pass


def lock_run(db: Session, run_id: int) -> None:
    # Serialize stop and publication without locking other runs on PostgreSQL.
    db.execute(
        update(m.PipelineRun)
        .where(m.PipelineRun.id == run_id)
        .values(status=m.PipelineRun.status)
        .execution_options(synchronize_session=False)
    )


def request_stop(db: Session, run: m.PipelineRun, actor_id: UUID) -> None:
    lock_run(db, run.id)
    db.refresh(run)
    control = run.control
    if control is None:
        raise StopConflict("This run started on a worker without stop support.")
    if control.requested_at is not None:
        db.commit()
        return
    if run_status(run) != "running":
        raise StopConflict("Only an active run can be stopped.")
    control.requested_by = actor_id
    control.requested_at = datetime.now(UTC)
    db.commit()


def check_stop(db: Session, run_id: int) -> None:
    # Keep the polling session separate from the worker's result transaction.
    with Session(db.get_bind()) as observer:
        requested_at = observer.scalar(
            select(m.PipelineRunControl.requested_at).where(m.PipelineRunControl.run_id == run_id)
        )
        if requested_at is not None:
            raise StopRequested(STOPPED)


def prepare_raw_batch(feature_id: UUID, filename: str, content: bytes) -> m.RawBatch:
    if (
        not filename.lower().endswith(".csv")
        or "/" in filename
        or "\\" in filename
        or not filename.isprintable()
    ):
        raise ValueError("Supply a CSV filename without directory components.")
    columns, rows = parse_csv(content)
    return m.RawBatch(
        feature_id=feature_id,
        filename=filename,
        sha256=sha256(content),
        content=content,
        row_count=len(rows),
        columns=columns,
        created_at=datetime.now(UTC),
    )


def stage_raw_batch(db: Session, batch: m.RawBatch) -> tuple[m.RawBatch, bool]:
    identity = select(m.RawBatch).where(
        m.RawBatch.feature_id == batch.feature_id,
        m.RawBatch.sha256 == batch.sha256,
    )
    if existing := db.scalar(identity):
        return existing, False
    try:
        with db.begin_nested():
            db.add(batch)
            db.flush()
    except IntegrityError:
        if existing := db.scalar(identity):
            return existing, False
        raise
    return batch, True


def land_batch(
    db: Session,
    feature_id: UUID,
    filename: str,
    content: bytes,
) -> tuple[m.RawBatch, bool]:
    batch, created = stage_raw_batch(db, prepare_raw_batch(feature_id, filename, content))
    db.commit()
    return batch, created


def passing_verification(verification_id: UUID | None = None):
    """Reuse matching checks for a release with independent approval."""
    independent_approval = (
        select(m.ReleaseAuthorization.release_id)
        .where(
            m.ReleaseAuthorization.release_id == m.Release.id,
            m.ReleaseAuthorization.approved_by != m.ReleaseAuthorization.submitted_by,
            m.ReleaseAuthorization.approved_manifest_sha256 == m.Release.manifest_sha256,
        )
        .correlate(m.Release)
        .exists()
    )
    checks = (
        select(m.ReleaseCheck.id)
        .where(
            m.ReleaseCheck.release_id == m.Release.id,
            m.Release.approved_at.is_not(None),
            independent_approval,
            m.ReleaseCheck.outcome == m.VerificationOutcome.PASSED,
            m.ReleaseCheck.actual_rows == m.Release.manifest["expected_rows"].as_integer(),
            m.ReleaseCheck.actual_sha256 == m.Release.manifest["expected_rows_sha256"].as_string(),
        )
        .order_by(m.ReleaseCheck.created_at.desc(), m.ReleaseCheck.id)
    )
    if verification_id is not None:
        checks = checks.where(m.ReleaseCheck.id == verification_id)
    return checks


def verified_batch_manifest(
    db: Session,
    release: m.Release,
    batch: m.RawBatch,
    *,
    verification_id: UUID | None = None,
) -> tuple[ReleaseManifest, UUID]:
    if release.feature_id != batch.feature_id:
        raise verify_release.VerificationError(
            "Choose a batch that belongs to the release feature."
        )
    manifest = verify_release.approved_manifest(release)
    verification_id = db.scalar(
        passing_verification(verification_id).where(m.Release.id == release.id).limit(1)
    )
    if verification_id is None:
        raise verify_release.VerificationError("The release needs passing fixture verification.")
    return manifest, verification_id


def stage_run(
    db: Session,
    release: m.Release,
    batch: m.RawBatch,
    *,
    deployment: m.ProductionDeployment | None = None,
) -> tuple[m.PipelineRun, ReleaseManifest]:
    manifest, verification_id = verified_batch_manifest(
        db, release, batch, verification_id=deployment.verification_id if deployment else None
    )

    started_at = datetime.now(UTC)
    run = m.PipelineRun(
        batch_id=batch.id,
        release_id=release.id,
        verification_id=verification_id,
        deployment_id=deployment.id if deployment else None,
        status=m.PipelineStatus.RUNNING,
        started_at=started_at,
        detail="Running PySpark.",
        flow_trace=m.PipelineRunTrace(),
        control=m.PipelineRunControl(),
    )
    db.add(run)
    return run, manifest


def execute_run(
    db: Session,
    run: m.PipelineRun,
    manifest: ReleaseManifest,
    git: GitSource,
    *,
    on_result: Callable[[m.PipelineRun], None] | None = None,
) -> m.PipelineRun:
    started_at = as_utc(run.started_at)
    content, digest = run.batch.content, run.batch.sha256
    run_id, trace, control = run.id, run.flow_trace, run.control
    # Release the database connection and transaction before waiting on Spark.
    db.commit()

    stage = m.PipelineStage.RAW
    mapped = candidate = interruption = None
    failure_stage = None
    quality_results = []
    cleanup_failed = False

    def observe_stop() -> None:
        check_stop(db, run_id)

    try:
        observe_stop()
        if sha256(content) != digest:
            raise verify_release.VerificationError("The raw batch fingerprint has changed.")
        stage = m.PipelineStage.MAPPING
        source = prepare_input(content, manifest.mapping)
        if manifest.mapping is not None:
            mapped = source, sha256(source)
        stage = m.PipelineStage.SPARK
        with verify_release.prepared_job(git, manifest, source) as directory:
            output = verify_release.container_rows(directory, manifest.image_id, observe_stop)
        candidate = output, fingerprint_rows(output)
        stage = m.PipelineStage.QUALITY
        quality_results = evaluate_quality(output, manifest.quality_policy)
        stage = m.PipelineStage.PUBLICATION
        if datetime.now(UTC) >= started_at + RUN_WINDOW:
            raise verify_release.VerificationError("The run expired before publication.")
    except StopRequested:
        status, detail = m.PipelineStatus.FAILED, STOPPED
    except (GitUnavailable, OSError, ValueError, verify_release.VerificationError) as exc:
        cleanup_failed = isinstance(exc, verify_release.ContainerCleanupError)
        failure_stage = stage
        status = m.PipelineStatus.FAILED
        detail = (
            "Could not prepare the batch files." if isinstance(exc, OSError) else str(exc)[:200]
        )
    except KeyboardInterrupt as exc:
        interruption = exc
        failure_stage = stage
        status, detail = m.PipelineStatus.FAILED, "The operator interrupted the run."
    else:
        blocks = blocking_failures(quality_results)
        if blocks:
            status = m.PipelineStatus.FAILED
            detail = f"Publication blocked by {blocks} data quality check(s)."
        else:
            status, detail = m.PipelineStatus.SUCCEEDED, "Curated snapshot created."

    lock_run(db, run_id)
    finished_at = datetime.now(UTC)
    stopped = False
    if control is not None:
        db.refresh(control)
        if control.requested_at is not None:
            candidate, quality_results = None, []
            status = m.PipelineStatus.FAILED
            if not cleanup_failed:
                control.stopped_at = finished_at
                status, detail, failure_stage = m.PipelineStatus.FAILED, STOPPED, None
                stopped = True
    if trace is not None:
        trace.failed_stage = failure_stage
        if mapped is not None:
            trace.mapped_content, trace.mapped_sha256 = mapped
    if candidate is not None:
        run.output, fingerprint = candidate
        run.output_rows, run.output_sha256 = fingerprint.count, fingerprint.sha256
    record_quality(db, run_id, quality_results)
    run.status, run.detail, run.finished_at = status, detail, finished_at
    if on_result is not None and (interruption is None or stopped):
        on_result(run)
    db.commit()
    if interruption is not None:
        raise interruption
    return run


def record_quality(db: Session, run_id: int, results: list[RuleResult]) -> None:
    db.add_all(
        [
            m.QualityResult(
                pipeline_run_id=run_id,
                rule_key=result.rule.key,
                rule_title=result.rule.title,
                severity=result.rule.severity,
                requirement_id=result.rule.requirement_id,
                violations=result.violations,
                sample_rows=result.sample_rows,
                detail=result.detail,
                finding_state=m.FindingState.OPEN if result.violations else None,
            )
            for result in results
        ]
    )


def run_batch(db: Session, release: m.Release, batch: m.RawBatch, git: GitSource) -> m.PipelineRun:
    run, manifest = stage_run(db, release, batch)
    db.commit()
    try:
        return execute_run(db, run, manifest, git)
    except KeyboardInterrupt:
        return run


def run_status(run: m.PipelineRun) -> str:
    if run.status == m.PipelineStatus.RUNNING:
        if datetime.now(UTC) >= as_utc(run.started_at) + RUN_WINDOW:
            return "interrupted"
        if run.control is not None and run.control.requested_at is not None:
            return "stopping"
    if run.control is not None and run.control.stopped_at is not None:
        return "stopped"
    return run.status.value


def run_detail(run: m.PipelineRun, status: str) -> str:
    return STOPPING if status == "stopping" else run.detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_id", type=UUID)
    parser.add_argument("batch_id", type=UUID)
    args = parser.parse_args()

    engine = build_engine(database_url())
    try:
        with Session(engine) as db:
            release = db.get(m.Release, args.release_id)
            batch = db.get(m.RawBatch, args.batch_id)
            if release is None or batch is None:
                parser.exit(2, "Release or raw batch not found.\n")
            try:
                run = run_batch(db, release, batch, configured_git_source())
            except verify_release.VerificationError as exc:
                parser.exit(2, f"{exc}\n")
            print(f"Run {run.id} {run_status(run)}: {run.detail}")
            return 0 if run.status == m.PipelineStatus.SUCCEEDED else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
