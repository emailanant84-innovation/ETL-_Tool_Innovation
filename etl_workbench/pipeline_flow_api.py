from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import contains_eager, joinedload

from etl_workbench import models as m
from etl_workbench.database import Db
from etl_workbench.git_source import sha256
from etl_workbench.pipeline import run_status
from etl_workbench.pipeline_api import Preview, csv_preview, rows_preview
from etl_workbench.release_contract import fingerprint_rows
from etl_workbench.verify_release import VerificationError, checked_manifest

router = APIRouter(
    prefix="/api/features/{feature_id}/pipeline/runs/{run_id}/flow", tags=["Pipeline run flow"]
)

StageStatus = Literal[
    "complete", "skipped", "failed", "blocked", "warning", "pending", "not_reached", "not_recorded"
]


class StageView(BaseModel):
    stage: m.PipelineStage
    status: StageStatus
    detail: str
    sha256: str | None = None


class RuleView(BaseModel):
    title: str
    severity: str
    violations: int
    detail: str


class FlowView(BaseModel):
    stages: list[StageView]
    quality_rules: list[RuleView]


def feature_run(db: Db, feature_id: UUID, run_id: int) -> m.PipelineRun:
    run = db.scalar(
        select(m.PipelineRun)
        .join(m.PipelineRun.batch)
        .where(m.PipelineRun.id == run_id, m.RawBatch.feature_id == feature_id)
        .options(
            contains_eager(m.PipelineRun.batch),
            joinedload(m.PipelineRun.release),
            joinedload(m.PipelineRun.flow_trace),
        )
    )
    if run is None:
        raise HTTPException(404, "Pipeline run not found in this feature.")
    return run


def describe_flow(db: Db, run: m.PipelineRun) -> FlowView:
    try:
        manifest = checked_manifest(run.release)
    except (ValueError, VerificationError) as exc:
        raise HTTPException(409, "The stored release manifest could not be verified.") from exc
    run_state = run_status(run)
    trace = run.flow_trace
    failed = trace.failed_stage if trace else None

    def unavailable(stage: m.PipelineStage) -> StageView:
        if failed == stage:
            return StageView(stage=stage, status="failed", detail=run.detail)
        if run_state == "running":
            return StageView(
                stage=stage, status="pending", detail="Waiting for this run to finish."
            )
        if trace is None and stage != m.PipelineStage.PUBLICATION:
            return StageView(
                stage=stage, status="not_recorded", detail="This run predates stage capture."
            )
        return StageView(
            stage=stage,
            status="not_reached",
            detail="This stage has no recorded result for the run.",
        )

    raw = (
        StageView(
            stage=m.PipelineStage.RAW,
            status="complete",
            detail=run.batch.filename,
            sha256=run.batch.sha256,
        )
        if failed != m.PipelineStage.RAW
        else unavailable(m.PipelineStage.RAW)
    )

    mapping = unavailable(m.PipelineStage.MAPPING)
    if manifest.mapping is None:
        mapping = StageView(
            stage=m.PipelineStage.MAPPING,
            status="skipped",
            detail="This release uses raw CSV input.",
        )
    elif trace and trace.mapped_sha256 is not None:
        mapping = StageView(
            stage=m.PipelineStage.MAPPING,
            status="complete",
            detail=f"{manifest.mapping.name} · {manifest.mapping.version}",
            sha256=trace.mapped_sha256,
        )

    candidate_sha = run.output_sha256
    spark = (
        StageView(
            stage=m.PipelineStage.SPARK,
            status="complete",
            detail=f"{manifest.job.path} · {manifest.commit_sha[:12]}",
            sha256=candidate_sha,
        )
        if candidate_sha is not None
        else unavailable(m.PipelineStage.SPARK)
    )

    rules = (
        db.scalars(
            select(m.QualityResult)
            .where(m.QualityResult.pipeline_run_id == run.id)
            .order_by(m.QualityResult.rule_key)
        ).all()
        if manifest.quality_policy is not None
        else []
    )
    blocking = any(rule.violations and rule.severity == "blocking" for rule in rules)
    quality = unavailable(m.PipelineStage.QUALITY)
    if manifest.quality_policy is None:
        quality = StageView(
            stage=m.PipelineStage.QUALITY,
            status="skipped",
            detail="This release has no data quality policy.",
        )
    elif rules:
        status: StageStatus = "complete"
        if blocking:
            status = "blocked"
        elif any(rule.violations for rule in rules):
            status = "warning"
        quality = StageView(
            stage=m.PipelineStage.QUALITY,
            status=status,
            detail=f"{manifest.quality_policy.name} · {manifest.quality_policy.version}",
            sha256=candidate_sha,
        )

    publication = unavailable(m.PipelineStage.PUBLICATION)
    if run_state == "succeeded" and candidate_sha is not None:
        publication = StageView(
            stage=m.PipelineStage.PUBLICATION,
            status="complete",
            detail="This run published the candidate as curated output.",
            sha256=candidate_sha,
        )
    elif blocking and failed != m.PipelineStage.PUBLICATION:
        publication = StageView(
            stage=m.PipelineStage.PUBLICATION, status="blocked", detail=run.detail
        )

    return FlowView(
        stages=[raw, mapping, spark, quality, publication],
        quality_rules=[
            RuleView(
                title=rule.rule_title,
                severity=rule.severity,
                violations=rule.violations,
                detail=rule.detail,
            )
            for rule in rules
        ],
    )


@router.get("", response_model=FlowView)
def run_flow(feature_id: UUID, run_id: int, db: Db):
    return describe_flow(db, feature_run(db, feature_id, run_id))


@router.get("/{stage}/preview", response_model=Preview)
def stage_preview(feature_id: UUID, run_id: int, stage: m.PipelineStage, db: Db):
    run = feature_run(db, feature_id, run_id)
    flow = describe_flow(db, run)
    recorded = next(item for item in flow.stages if item.stage == stage)
    if recorded.sha256 is None:
        raise HTTPException(409, "This stage has no recorded data preview for this run.")

    try:
        if stage in (m.PipelineStage.RAW, m.PipelineStage.MAPPING):
            content = (
                run.batch.content if stage == m.PipelineStage.RAW else run.flow_trace.mapped_content
            )
            if content is not None and sha256(content) == recorded.sha256:
                return csv_preview(content)
        elif run.output is not None:
            digest = fingerprint_rows(run.output)
            if (digest.sha256, digest.count) == (recorded.sha256, run.output_rows):
                return rows_preview(run.output)
    except ValueError as exc:
        raise HTTPException(409, "The recorded stage data could not be verified.") from exc
    raise HTTPException(409, "The recorded stage data fingerprint has changed.")
