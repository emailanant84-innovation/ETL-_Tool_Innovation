from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from etl_workbench import models as m
from etl_workbench.auth import AUTHOR, VALIDATOR
from etl_workbench.database import Db, require
from etl_workbench.pipeline_api import Preview, rows_preview
from etl_workbench.quality_engine import evaluator_sha256
from etl_workbench.quality_spec import QualityPolicyCreate, QualityPolicySnapshot
from etl_workbench.schemas import Input, Record, Timestamp

router = APIRouter(prefix="/api", tags=["Data quality"])


class FindingUpdate(Input):
    finding_state: m.FindingState
    assignee: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)] = ""
    revision: int = Field(ge=0)

    @model_validator(mode="after")
    def require_resolution(self):
        if self.finding_state == m.FindingState.RESOLVED and not self.note:
            raise ValueError("Add a resolution note to resolve this finding.")
        return self


class QualityResultView(Record):
    pipeline_run_id: int
    rule_key: str
    rule_title: str
    severity: str
    requirement_id: UUID | None
    violations: int
    sample_rows: list[int]
    detail: str
    finding_state: m.FindingState | None
    assignee: str
    note: str
    revision: int
    created_at: Timestamp


class ResultEvidence(QualityResultView):
    deployment_id: int | None
    raw_batch_id: UUID
    raw_dataset_id: UUID | None
    curated_dataset_id: UUID | None
    output_sha256: str
    run_status: m.PipelineStatus
    release_version: str
    policy_name: str
    policy_version: str


def policy_snapshot(policy: m.QualityPolicyVersion) -> QualityPolicySnapshot:
    return QualityPolicySnapshot(
        id=policy.id,
        name=policy.name,
        version=policy.version,
        rules=policy.rules,
        evaluator_sha256=policy.evaluator_sha256,
    )


def feature_policy(db: Db, feature_id: UUID, policy_id: UUID) -> QualityPolicySnapshot:
    policy = require(db, m.QualityPolicyVersion, policy_id)
    if policy.feature_id != feature_id:
        raise HTTPException(404, "Quality policy version not found in this feature.")
    return policy_snapshot(policy)


@router.get("/features/{feature_id}/quality/policies", response_model=list[QualityPolicySnapshot])
def list_policies(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    policies = db.scalars(
        select(m.QualityPolicyVersion)
        .where(m.QualityPolicyVersion.feature_id == feature_id)
        .order_by(m.QualityPolicyVersion.created_at.desc(), m.QualityPolicyVersion.id)
    ).all()
    return [policy_snapshot(policy) for policy in policies]


@router.post(
    "/features/{feature_id}/quality/policies",
    status_code=201,
    response_model=QualityPolicySnapshot,
    dependencies=[AUTHOR],
)
def create_policy(feature_id: UUID, payload: QualityPolicyCreate, db: Db):
    require(db, m.Feature, feature_id)
    requirement_ids = {rule.requirement_id for rule in payload.rules if rule.requirement_id}
    if requirement_ids:
        valid = set(
            db.scalars(
                select(m.StorySubtask.id)
                .join(m.Story)
                .where(
                    m.Story.feature_id == feature_id,
                    m.StorySubtask.kind == m.SubtaskKind.TECHNICAL_REQUIREMENT,
                    m.StorySubtask.id.in_(requirement_ids),
                )
            )
        )
        if valid != requirement_ids:
            raise HTTPException(422, "Select technical requirements in this feature.")
    policy = m.QualityPolicyVersion(
        feature_id=feature_id,
        evaluator_sha256=evaluator_sha256(),
        **payload.model_dump(mode="json"),
    )
    db.add(policy)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This quality policy version already exists.") from exc
    return policy_snapshot(policy)


@router.get("/features/{feature_id}/quality/results", response_model=list[ResultEvidence])
def list_results(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    datasets = db.scalars(
        select(m.LakehouseDataset).where(m.LakehouseDataset.feature_id == feature_id)
    ).all()
    raw = {row.raw_batch_id: row.id for row in datasets if row.pipeline_run_id is None}
    curated = {row.pipeline_run_id: row.id for row in datasets if row.pipeline_run_id is not None}
    results = db.scalars(
        select(m.QualityResult)
        .join(m.QualityResult.run)
        .join(m.PipelineRun.batch)
        .where(m.RawBatch.feature_id == feature_id)
        .options(joinedload(m.QualityResult.run).joinedload(m.PipelineRun.release))
        .order_by(m.QualityResult.pipeline_run_id.desc(), m.QualityResult.rule_key)
    )
    views = []
    for result in results:
        run = result.run
        policy = run.release.manifest["quality_policy"]
        views.append(
            ResultEvidence(
                **QualityResultView.model_validate(result).model_dump(),
                deployment_id=run.deployment_id,
                raw_batch_id=run.batch_id,
                raw_dataset_id=raw.get(run.batch_id),
                curated_dataset_id=curated.get(run.id),
                output_sha256=run.output_sha256,
                run_status=run.status,
                release_version=run.release.version,
                policy_name=policy["name"],
                policy_version=policy["version"],
            )
        )
    return views


@router.patch(
    "/quality/results/{result_id}/triage",
    response_model=QualityResultView,
    dependencies=[VALIDATOR],
)
def triage_finding(result_id: UUID, payload: FindingUpdate, db: Db):
    result = require(db, m.QualityResult, result_id)
    if result.finding_state is None:
        raise HTTPException(422, "Triage is available for failed quality checks.")
    saved = db.execute(
        update(m.QualityResult)
        .where(
            m.QualityResult.id == result_id,
            m.QualityResult.revision == payload.revision,
        )
        .values(
            **payload.model_dump(exclude={"revision"}),
            revision=payload.revision + 1,
        )
    )
    if saved.rowcount != 1:
        raise HTTPException(409, "This finding changed. Refresh before saving your update.")
    db.commit()
    return result


@router.get("/quality/results/{result_id}/evidence", response_model=Preview)
def evidence(result_id: UUID, db: Db):
    result = require(db, m.QualityResult, result_id)
    rows = result.run.output
    if rows is None:
        raise HTTPException(409, "The candidate rows are unavailable for this run.")
    return rows_preview([rows[number - 1] for number in result.sample_rows])
