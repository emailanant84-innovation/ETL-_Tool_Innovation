"""Pin Git validation programs and process requests on the development worker."""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench.database import lock_scheduler
from etl_workbench.execution_queue import ACTIVE, EXPIRED, ExecutionConflict
from etl_workbench.git_source import GitSource, GitUnavailable, sha256
from etl_workbench.pipeline import RUN_WINDOW
from etl_workbench.release_contract import canonical_rows
from etl_workbench.schemas import ImageId, ScriptProgramInput
from etl_workbench.validation import lock_final_review
from etl_workbench.verify_release import (
    SPARK_ARGS,
    SPARK_ENTRYPOINT,
    VerificationError,
    prepared_files,
    run_container,
)

HARNESS = Path(__file__).with_name("script_harness.py")
RESULT_PREFIX = b"WORKBENCH_VALIDATION "
MAX_SOURCE_CHARS = 100_000


def configured_image() -> str:
    try:
        return TypeAdapter(ImageId).validate_python(os.environ.get("ETL_VALIDATION_IMAGE_ID"))
    except ValueError as exc:
        raise VerificationError(
            "Configure ETL_VALIDATION_IMAGE_ID with a local Spark image ID on the API and worker."
        ) from exc


def pin_program(
    git: GitSource, payload: ScriptProgramInput, author_id: UUID
) -> tuple[str, m.ScriptProgram]:
    if not payload.path.endswith(".py"):
        raise ValueError("Choose a committed .py file.")
    blob = git.read_blob(payload.commit_sha, payload.path)
    try:
        source = blob.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Choose a UTF-8 Python file.") from exc
    if not source.strip() or "\0" in source or len(source) > MAX_SOURCE_CHARS:
        raise ValueError("Choose a Python file with 1 to 100,000 characters of source.")
    return source, m.ScriptProgram(
        **payload.model_dump(),
        source_sha256=sha256(blob),
        harness_sha256=sha256(HARNESS.read_bytes()),
        image_id=configured_image(),
        submitted_by=author_id,
    )


def require_approval(program: m.ScriptProgram) -> None:
    if program.approved_at is None or program.approved_by in (None, program.submitted_by):
        raise ExecutionConflict("An independent approver must approve this script before it runs.")


def enqueue(
    db: Session, program: m.ScriptProgram, snapshot: m.RawBatch | m.PipelineRun, actor_id: UUID
) -> tuple[m.ScriptExecution, bool]:
    require_approval(program)
    if program.image_id != configured_image():
        raise ExecutionConflict(
            "The validation image changed. Submit the script for review with the current image."
        )
    landed = isinstance(snapshot, m.RawBatch)
    batch_id = snapshot.id if landed else None
    pipeline_run_id = None if landed else snapshot.id
    lock_scheduler(db)
    now = datetime.now(UTC)
    expire_running(db, now)
    existing = db.scalar(
        select(m.ScriptExecution).where(
            m.ScriptExecution.script_id == program.script_id,
            m.ScriptExecution.batch_id == batch_id,
            m.ScriptExecution.pipeline_run_id == pipeline_run_id,
            m.ScriptExecution.state.in_(ACTIVE),
        )
    )
    request = existing or m.ScriptExecution(
        script_id=program.script_id,
        batch_id=batch_id,
        pipeline_run_id=pipeline_run_id,
        snapshot_sha256=snapshot.sha256 if landed else snapshot.output_sha256,
        requested_by=actor_id,
        state=m.ExecutionState.QUEUED,
        detail="Waiting for a validation worker.",
        created_at=now,
    )
    if existing is None:
        db.add(request)
    db.commit()
    return request, existing is None


def cancel(db: Session, request: m.ScriptExecution) -> None:
    lock_scheduler(db)
    changed = db.execute(
        update(m.ScriptExecution)
        .where(
            m.ScriptExecution.id == request.id, m.ScriptExecution.state == m.ExecutionState.QUEUED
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


def expire_running(db: Session, now: datetime) -> None:
    db.execute(
        update(m.ScriptExecution)
        .where(
            m.ScriptExecution.state == m.ExecutionState.RUNNING,
            m.ScriptExecution.started_at <= now - RUN_WINDOW,
        )
        .values(state=m.ExecutionState.INTERRUPTED, detail=EXPIRED, finished_at=now)
    )


def finish(
    db: Session,
    request_id: UUID,
    state: m.ExecutionState,
    outcome: m.RunOutcome | None,
    detail: str,
) -> None:
    epic_id = None
    if outcome is not None:
        epic_id = db.scalar(
            select(m.ValidationTask.epic_id)
            .join(m.TestScript, m.TestScript.task_id == m.ValidationTask.id)
            .join(m.ScriptExecution, m.ScriptExecution.script_id == m.TestScript.id)
            .where(m.ScriptExecution.id == request_id)
        )
        lock_final_review(db, epic_id)
    now = datetime.now(UTC)
    changed = db.execute(
        update(m.ScriptExecution)
        .where(
            m.ScriptExecution.id == request_id,
            m.ScriptExecution.state == m.ExecutionState.RUNNING,
            m.ScriptExecution.started_at > now - RUN_WINDOW,
        )
        .values(state=state, outcome=outcome, detail=detail[:240], finished_at=now)
    )
    if changed.rowcount and epic_id is not None:
        lock_final_review(db, epic_id, invalidate=True)
    expire_running(db, now)
    db.commit()


def materialize(db: Session, request: m.ScriptExecution) -> tuple[str, bytes]:
    if request.batch_id is not None:
        batch = db.get(m.RawBatch, request.batch_id)
        filename, data = "snapshot.csv", batch.content
    else:
        run = db.get(m.PipelineRun, request.pipeline_run_id)
        if run.status != m.PipelineStatus.SUCCEEDED or run.output is None:
            raise VerificationError("The curated snapshot is unavailable.")
        filename, data = "snapshot.jsonl", canonical_rows(run.output)
    if sha256(data) != request.snapshot_sha256:
        raise VerificationError("The snapshot fingerprint has changed since queuing.")
    return filename, data


def execute(db: Session, request: m.ScriptExecution, git: GitSource) -> m.RunOutcome:
    program = request.program
    require_approval(program)
    image_id = configured_image()
    if program.image_id != image_id:
        raise VerificationError("The worker image differs from the approved script image.")
    source = git.read_blob(program.commit_sha, program.path)
    if sha256(source) != program.source_sha256:
        raise VerificationError("The Git script differs from the reviewed source.")
    harness = HARNESS.read_bytes()
    if sha256(harness) != program.harness_sha256:
        raise VerificationError("The worker harness differs from the approved script harness.")
    filename, data = materialize(db, request)
    runtime = program.runtime
    db.commit()
    with prepared_files(
        {"harness.py": harness, "validation.py": source, filename: data}
    ) as directory:
        args = [
            "/workbench/harness.py",
            runtime.value,
            "/workbench/validation.py",
            f"/workbench/{filename}",
        ]
        if runtime == m.ScriptRuntime.PYSPARK:
            output = run_container(directory, image_id, SPARK_ENTRYPOINT, [*SPARK_ARGS, *args])
        else:
            output = run_container(directory, image_id, "/usr/bin/python3", args)
    results = [
        line.removeprefix(RESULT_PREFIX)
        for line in output.splitlines()
        if line.startswith(RESULT_PREFIX)
    ]
    if results == [b"passed"]:
        return m.RunOutcome.PASSED
    if results == [b"failed"]:
        return m.RunOutcome.FAILED
    raise VerificationError("The script must return one boolean validation result.")


def process_next(db: Session, git: GitSource) -> m.ScriptExecution | None:
    lock_scheduler(db)
    now = datetime.now(UTC)
    expire_running(db, now)
    request = db.scalar(
        select(m.ScriptExecution)
        .where(m.ScriptExecution.state == m.ExecutionState.QUEUED)
        .order_by(m.ScriptExecution.created_at, m.ScriptExecution.id)
        .limit(1)
    )
    if request is None:
        db.commit()
        return None
    request_id = request.id
    request.state = m.ExecutionState.RUNNING
    request.started_at = now
    request.detail = "Running the approved validation script."
    db.commit()
    try:
        outcome = execute(db, request, git)
    except (ExecutionConflict, VerificationError, GitUnavailable, ValueError) as exc:
        db.rollback()
        finish(db, request_id, m.ExecutionState.FAILED, m.RunOutcome.BLOCKED, str(exc))
    except OSError:
        db.rollback()
        finish(
            db,
            request_id,
            m.ExecutionState.FAILED,
            m.RunOutcome.BLOCKED,
            "The worker could not prepare validation files.",
        )
    except KeyboardInterrupt:
        db.rollback()
        finish(db, request_id, m.ExecutionState.INTERRUPTED, None, "The worker was stopped.")
        raise
    else:
        detail = (
            "The validation returned true."
            if outcome == m.RunOutcome.PASSED
            else "The validation returned false."
        )
        finish(db, request_id, m.ExecutionState.SUCCEEDED, outcome, detail)
    return request
