"""Run an approved and verified PySpark release against a landed development batch."""

import argparse
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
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
    trace = run.flow_trace
    # Release the database connection and transaction before waiting on Spark.
    db.commit()

    stage = m.PipelineStage.RAW
    mapped = candidate = interruption = None
    try:
        if sha256(content) != digest:
            raise verify_release.VerificationError("The raw batch fingerprint has changed.")
        stage = m.PipelineStage.MAPPING
        source = prepare_input(content, manifest.mapping)
        if manifest.mapping is not None:
            mapped = source, sha256(source)
        stage = m.PipelineStage.SPARK
        with verify_release.prepared_job(git, manifest, source) as directory:
            output = verify_release.container_rows(directory, manifest.image_id)
        candidate = output, fingerprint_rows(output)
        stage = m.PipelineStage.QUALITY
        quality_results = record_quality(db, run.id, output, manifest)
        stage = m.PipelineStage.PUBLICATION
        if datetime.now(UTC) >= started_at + RUN_WINDOW:
            raise verify_release.VerificationError("The run expired before publication.")
    except (GitUnavailable, OSError, ValueError, verify_release.VerificationError) as exc:
        if trace is not None:
            trace.failed_stage = stage
        run.status = m.PipelineStatus.FAILED
        run.detail = (
            "Could not prepare the batch files." if isinstance(exc, OSError) else str(exc)[:200]
        )
    except KeyboardInterrupt as exc:
        interruption = exc
        if trace is not None:
            trace.failed_stage = stage
        run.status = m.PipelineStatus.FAILED
        run.detail = "The operator interrupted the run."
    else:
        blocks = blocking_failures(quality_results)
        if blocks:
            run.status = m.PipelineStatus.FAILED
            run.detail = f"Publication blocked by {blocks} data quality check(s)."
        else:
            run.status = m.PipelineStatus.SUCCEEDED
            run.detail = "Curated snapshot created."

    if trace is not None and mapped is not None:
        trace.mapped_content, trace.mapped_sha256 = mapped
    if candidate is not None:
        run.output, fingerprint = candidate
        run.output_rows, run.output_sha256 = fingerprint.count, fingerprint.sha256
    run.finished_at = datetime.now(UTC)
    if interruption is not None:
        db.commit()
        raise interruption
    if on_result is not None:
        on_result(run)
    db.commit()
    return run


def record_quality(
    db: Session, run_id: int, output: list[dict], manifest: ReleaseManifest
) -> list[RuleResult]:
    results = evaluate_quality(output, manifest.quality_policy)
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
    return results


def run_batch(db: Session, release: m.Release, batch: m.RawBatch, git: GitSource) -> m.PipelineRun:
    run, manifest = stage_run(db, release, batch)
    db.commit()
    try:
        return execute_run(db, run, manifest, git)
    except KeyboardInterrupt:
        return run


def run_status(run: m.PipelineRun) -> str:
    if (
        run.status == m.PipelineStatus.RUNNING
        and datetime.now(UTC) >= as_utc(run.started_at) + RUN_WINDOW
    ):
        return "interrupted"
    return run.status.value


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
            print(f"Run {run.id} {run.status.value}: {run.detail}")
            return 0 if run.status == m.PipelineStatus.SUCCEEDED else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
