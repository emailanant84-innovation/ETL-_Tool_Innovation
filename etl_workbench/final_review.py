"""Assemble a review from the newest recorded evidence for each validation."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import InstrumentedAttribute, Session, joinedload, selectinload

from etl_workbench import models as m
from etl_workbench.git_source import sha256
from etl_workbench.query_api import Curated, Landed, SnapshotRef
from etl_workbench.release_contract import canonical_json
from etl_workbench.schemas import FindingView, Record, Timestamp
from etl_workbench.validation import stage_task


class Evidence(Record):
    outcome: m.RunOutcome
    recorded_at: Timestamp
    detail: str
    snapshot: SnapshotRef | None = None
    snapshot_sha256: str | None = None


class Check(Record):
    title: str
    kind: Literal["manual", "python", "pyspark", "sql"]
    requirement_ids: list[UUID]
    code_revision: str | None = None
    evidence: Evidence | None


class Requirement(Record):
    title: str
    story_title: str


class ReviewEvidence(BaseModel):
    requirements: list[Requirement]
    checks: list[Check]
    findings: list[FindingView]

    def fingerprint(self) -> str:
        return sha256(canonical_json(self.model_dump(mode="json")))


class Readiness(BaseModel):
    requirements: int
    uncovered_requirements: int
    checks_without_results: int
    failed_checks: int
    blocked_checks: int
    open_findings: int
    ready: bool


def readiness(evidence: ReviewEvidence) -> Readiness:
    covered = {requirement for item in evidence.checks for requirement in item.requirement_ids}
    uncovered = sum(item.id not in covered for item in evidence.requirements)
    missing = sum(item.evidence is None for item in evidence.checks)
    outcomes = [item.evidence.outcome for item in evidence.checks if item.evidence]
    failed = outcomes.count(m.RunOutcome.FAILED)
    blocked = outcomes.count(m.RunOutcome.BLOCKED)
    findings = sum(item.status != m.TaskStatus.COMPLETE for item in evidence.findings)
    return Readiness(
        requirements=len(evidence.requirements),
        uncovered_requirements=uncovered,
        checks_without_results=missing,
        failed_checks=failed,
        blocked_checks=blocked,
        open_findings=findings,
        ready=bool(evidence.requirements)
        and not any((uncovered, missing, failed, blocked, findings)),
    )


def latest_results[Result: (m.ScriptRun, m.ScriptExecution, m.SqlValidationRun)](
    db: Session, model: type[Result], key: InstrumentedAttribute[UUID], case_ids: list[UUID]
) -> dict[UUID, Result]:
    if not case_ids:
        return {}
    ranked = (
        select(
            model.id,
            key.label("case_id"),
            func.row_number()
            .over(partition_by=key, order_by=(model.created_at.desc(), model.id.desc()))
            .label("position"),
        )
        .where(key.in_(case_ids), model.outcome.is_not(None))
        .subquery()
    )
    rows = db.execute(
        select(ranked.c.case_id, model)
        .join(model, model.id == ranked.c.id)
        .where(ranked.c.position == 1)
    )
    return {case_id: run for case_id, run in rows}


def snapshot_evidence(run: m.ScriptExecution | m.SqlValidationRun) -> Evidence:
    return Evidence(
        id=run.id,
        outcome=run.outcome,
        recorded_at=run.finished_at if isinstance(run, m.ScriptExecution) else run.created_at,
        detail=run.detail,
        snapshot=Landed(id=run.batch_id)
        if run.batch_id is not None
        else Curated(id=run.pipeline_run_id),
        snapshot_sha256=run.snapshot_sha256,
    )


def collect_evidence(db: Session, feature_id: UUID) -> ReviewEvidence:
    execution = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    findings = stage_task(db, feature_id, m.ValidationStage.SCRIPT_FINDINGS)
    requirements = db.execute(
        select(m.StorySubtask.id, m.StorySubtask.title, m.Story.title)
        .join(m.Story)
        .where(
            m.Story.feature_id == feature_id,
            m.StorySubtask.kind == m.SubtaskKind.TECHNICAL_REQUIREMENT,
        )
        .order_by(m.Story.created_at, m.Story.id, m.StorySubtask.created_at, m.StorySubtask.id)
    )
    scripts = db.scalars(
        select(m.TestScript)
        .options(joinedload(m.TestScript.program), selectinload(m.TestScript.links))
        .where(m.TestScript.task_id == execution.id)
        .order_by(m.TestScript.created_at, m.TestScript.id)
    ).all()
    sql_checks = db.scalars(
        select(m.SqlValidationCheck)
        .options(selectinload(m.SqlValidationCheck.links))
        .where(m.SqlValidationCheck.task_id == execution.id)
        .order_by(m.SqlValidationCheck.created_at, m.SqlValidationCheck.id)
    ).all()
    manual = latest_results(
        db,
        m.ScriptRun,
        m.ScriptRun.script_id,
        [item.id for item in scripts if item.program is None],
    )
    automated = latest_results(
        db,
        m.ScriptExecution,
        m.ScriptExecution.script_id,
        [item.id for item in scripts if item.program is not None],
    )
    sql_runs = latest_results(
        db, m.SqlValidationRun, m.SqlValidationRun.check_id, [item.id for item in sql_checks]
    )
    checks = []
    for script in scripts:
        program = script.program
        if program is not None:
            run = automated.get(script.id)
            evidence = snapshot_evidence(run) if run is not None else None
        else:
            manual_run = manual.get(script.id)
            evidence = (
                Evidence(
                    id=manual_run.id,
                    outcome=manual_run.outcome,
                    recorded_at=manual_run.created_at,
                    detail=manual_run.notes,
                )
                if manual_run
                else None
            )
        checks.append(
            Check(
                id=script.id,
                title=script.title,
                kind=program.runtime.value if program else "manual",
                requirement_ids=[link.requirement_id for link in script.links],
                code_revision=f"{program.path} @ {program.commit_sha}" if program else None,
                evidence=evidence,
            )
        )
    for sql_check in sql_checks:
        sql_run = sql_runs.get(sql_check.id)
        checks.append(
            Check(
                id=sql_check.id,
                title=sql_check.name,
                kind="sql",
                requirement_ids=[link.requirement_id for link in sql_check.links],
                code_revision=f"Saved query revision {sql_check.query_revision}",
                evidence=snapshot_evidence(sql_run) if sql_run is not None else None,
            )
        )
    return ReviewEvidence(
        requirements=[
            Requirement(id=item, title=title, story_title=story)
            for item, title, story in requirements
        ],
        checks=checks,
        findings=[FindingView.model_validate(finding) for finding in findings.findings],
    )
